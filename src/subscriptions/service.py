"""Business logic for subscription management with Basil/Clover & idempotency support."""

import logging
import re
from datetime import UTC, datetime
from typing import Any, Optional

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.common.config import settings
from src.organizations.models import Organization
from src.subscriptions.models import (
    BillingHistory,
    CustomerSubscription,
    StripeWebhookEvent,
    SubscriptionPlan,
)
from src.subscriptions.schemas import (
    CheckoutSessionResponse,
    CustomerPortalResponse,
    PlanChangePreviewResponse,
    PlanChangeResponse,
    SubscriptionUsageResponse,
)
from src.subscriptions.stripe_helpers import (
    get_invoice_paid_at,
    get_invoice_subscription_id,
    get_legacy_charge_invoice_id,
    get_payment_intent_id,
    get_subscription_period,
    stripe_object_id,
)
from src.subscriptions.subscription_status import (
    is_entitled_status,
    is_live_status,
)

logger = logging.getLogger(__name__)
stripe.api_key = settings.STRIPE_SECRET_KEY

DISCOUNT_ERROR_RE = re.compile(r'\b(discount|coupon|promotion code)\b', re.I)


def _is_discount_rejection_error(exc: Exception) -> bool:
    if not isinstance(exc, stripe.InvalidRequestError):
        return False
    param = getattr(exc, 'param', None) or ''
    code = getattr(exc, 'code', None) or ''
    msg = str(exc)
    if param.startswith('discounts'):
        return True
    if code in {'coupon_expired', 'promotion_code_expired'}:
        return True
    return bool(DISCOUNT_ERROR_RE.search(msg))


def resolve_checkout_discount(promotion_code: str) -> Optional[dict[str, str]]:
    """Resolve a user-supplied promotion code or coupon ID against Stripe."""
    try:
        promos = stripe.PromotionCode.list(
            code=promotion_code, active=True, limit=1
        )
        if promos.data:
            return {'promotion_code': promos.data[0].id}
    except stripe.StripeError as exc:
        logger.warning(
            'Stripe promotion_code lookup failed for %s: %s',
            promotion_code,
            exc,
        )

    try:
        coupon = stripe.Coupon.retrieve(promotion_code)
        if getattr(coupon, 'valid', False):
            return {'coupon': coupon.id}
    except stripe.StripeError:
        pass

    return None


async def get_subscription_plans(
    db: AsyncSession, active_only: bool = True
) -> list[SubscriptionPlan]:
    """Get all subscription plans."""
    query = select(SubscriptionPlan).order_by(SubscriptionPlan.sort_order)

    if active_only:
        query = query.where(SubscriptionPlan.is_active == True)  # noqa: E712

    result = await db.execute(query)
    return list(result.scalars().all())


async def get_subscription_plan(
    db: AsyncSession, plan_id: int
) -> Optional[SubscriptionPlan]:
    """Get a subscription plan by ID."""
    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == plan_id)
    )
    return result.scalar_one_or_none()


async def get_subscription_plan_by_name(
    db: AsyncSession, name: str
) -> Optional[SubscriptionPlan]:
    """Get a subscription plan by name."""
    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.name == name)
    )
    return result.scalar_one_or_none()


async def get_subscription_plan_by_price_id(
    db: AsyncSession, price_id: str
) -> Optional[SubscriptionPlan]:
    """Resolve a subscription plan from either its monthly or yearly Stripe price ID."""
    if not price_id:
        return None
    result = await db.execute(
        select(SubscriptionPlan).where(
            (SubscriptionPlan.stripe_price_id_monthly == price_id)
            | (SubscriptionPlan.stripe_price_id_yearly == price_id)
        )
    )
    plan = result.scalar_one_or_none()
    if plan:
        return plan

    cfg = settings.STRIPE_PLANS.get(price_id)
    if cfg and cfg.get('name'):
        return await get_subscription_plan_by_name(db, cfg['name'])
    return None


async def _resolve_price_and_plan(
    db: AsyncSession,
    price_id: Optional[str],
    plan_name: Optional[str],
    cycle: str,
) -> tuple[str, Optional[SubscriptionPlan], str]:
    """Resolve Stripe price ID + plan row from either explicit price_id or (plan, cycle)."""
    if plan_name:
        plan_row = await get_subscription_plan_by_name(db, plan_name)
        resolved_price = None
        if plan_row:
            resolved_price = (
                plan_row.stripe_price_id_yearly
                if cycle == 'yearly'
                else plan_row.stripe_price_id_monthly
            )
        if not resolved_price:
            target_interval = 'year' if cycle == 'yearly' else 'month'
            for pid, cfg in settings.STRIPE_PLANS.items():
                if (
                    cfg.get('name') == plan_name
                    and cfg.get('interval') == target_interval
                ):
                    resolved_price = pid
                    break
        if not resolved_price:
            raise HTTPException(
                503,
                f'Stripe price is not configured for plan "{plan_name}" ({cycle})',
            )
        return resolved_price, plan_row, plan_name

    assert price_id is not None
    plan_row = await get_subscription_plan_by_price_id(db, price_id)
    resolved_name = (
        plan_row.name
        if plan_row
        else settings.STRIPE_PLANS.get(price_id, {}).get('name', 'starter')
    )
    return price_id, plan_row, resolved_name


async def get_organization_subscription(
    db: AsyncSession, organization_id: int
) -> Optional[CustomerSubscription]:
    """Get organization's current subscription."""
    result = await db.execute(
        select(CustomerSubscription)
        .options(selectinload(CustomerSubscription.plan))
        .where(CustomerSubscription.organization_id == organization_id)
    )
    return result.scalar_one_or_none()


async def create_checkout_session(
    db: AsyncSession,
    organization: Organization,
    price_id: Optional[str] = None,
    success_url: Optional[str] = None,
    cancel_url: Optional[str] = None,
    *,
    plan: Optional[str] = None,
    cycle: str = 'monthly',
    return_to: Optional[str] = None,
    promotion_code: Optional[str] = None,
    customer_email: Optional[str] = None,
) -> CheckoutSessionResponse:
    """Create a Stripe Checkout session with duplicate-sub guard and promo fallback."""
    if not settings.STRIPE_SECRET_KEY:
        raise HTTPException(503, 'Stripe not configured')

    subscription = await get_organization_subscription(db, organization.id)

    # Prevent duplicate concurrent subscriptions for the same organization
    if subscription and is_live_status(subscription.status):
        raise HTTPException(
            409,
            'This organization already has an active subscription. Use the plan change action to change plans.',
        )

    resolved_price_id, _plan_row, plan_name = await _resolve_price_and_plan(
        db, price_id, plan, cycle
    )

    if not subscription:
        subscription = CustomerSubscription(
            organization_id=organization.id,
            stripe_customer_id=organization.stripe_customer_id,
            status='incomplete',
        )
        db.add(subscription)
        await db.flush()

    # Reuse existing Stripe customer across abandoned checkout attempts
    stripe_customer_id = (
        subscription.stripe_customer_id or organization.stripe_customer_id
    )
    if not stripe_customer_id:
        try:
            customer = stripe.Customer.create(
                email=customer_email,
                name=organization.name,
                metadata={'organization_id': str(organization.id)},
            )
            stripe_customer_id = customer.id
            subscription.stripe_customer_id = stripe_customer_id
            organization.stripe_customer_id = stripe_customer_id
            await db.commit()
        except stripe.StripeError as exc:
            raise HTTPException(400, f'Stripe customer error: {str(exc)}')

    base_frontend = settings.FRONTEND_URL.rstrip('/')
    safe_return_path = return_to or '/settings/billing'
    computed_success_url = (
        success_url
        if success_url and '{CHECKOUT_SESSION_ID}' in success_url
        else f'{base_frontend}{safe_return_path}?success=true&session_id={{CHECKOUT_SESSION_ID}}'
    )
    computed_cancel_url = (
        cancel_url or f'{base_frontend}{safe_return_path}?canceled=true'
    )

    metadata = {
        'organization_id': str(organization.id),
        'subscription_id': str(subscription.id),
        'plan_name': plan_name,
        'billing_cycle': cycle,
    }
    base_params: dict[str, Any] = {
        'customer': stripe_customer_id,
        'payment_method_types': ['card'],
        'line_items': [{'price': resolved_price_id, 'quantity': 1}],
        'mode': 'subscription',
        'success_url': computed_success_url,
        'cancel_url': computed_cancel_url,
        'subscription_data': {'metadata': metadata},
        'metadata': metadata,
    }

    discount = (
        resolve_checkout_discount(promotion_code) if promotion_code else None
    )

    try:
        if discount:
            try:
                session = stripe.checkout.Session.create(
                    **base_params,
                    discounts=[discount],
                )
            except stripe.StripeError as discount_exc:
                if not _is_discount_rejection_error(discount_exc):
                    raise
                logger.warning(
                    '[Checkout] Promo "%s" rejected by Stripe; continuing without discount',
                    promotion_code,
                )
                session = stripe.checkout.Session.create(
                    **base_params,
                    allow_promotion_codes=True,
                )
        else:
            session = stripe.checkout.Session.create(
                **base_params,
                allow_promotion_codes=True,
            )

        if session.customer and not subscription.stripe_customer_id:
            subscription.stripe_customer_id = str(session.customer)
            organization.stripe_customer_id = str(session.customer)
            await db.commit()

        return CheckoutSessionResponse(
            session_id=session.id, checkout_url=session.url or ''
        )

    except stripe.StripeError as e:
        raise HTTPException(400, f'Stripe error: {str(e)}')


async def verify_checkout_session(
    db: AsyncSession,
    organization_id: int,
    session_id: str,
) -> tuple[str, Optional[str]]:
    """Retrieve and verify a returning Stripe Checkout session immediately.

    Closes the redirect/webhook race by applying the same idempotent upsert
    that the `checkout.session.completed` webhook runs.
    """
    if not settings.STRIPE_SECRET_KEY:
        raise HTTPException(503, 'Stripe not configured')

    try:
        session = stripe.checkout.Session.retrieve(session_id)
    except stripe.StripeError as exc:
        raise HTTPException(400, f'Unable to verify checkout session: {exc}')

    if session.mode != 'subscription' or session.status != 'complete':
        raise HTTPException(409, 'Checkout session is not complete')

    meta = session.metadata or {}
    meta_org_id = meta.get('organization_id') or meta.get('organizationId')
    if not meta_org_id or int(meta_org_id) != organization_id:
        raise HTTPException(
            403, 'Checkout session does not belong to this organization'
        )

    if not session.subscription:
        raise HTTPException(409, 'Checkout session has no subscription')

    plan_name = await handle_checkout_completed(db, session)
    return session.id, plan_name


async def preview_plan_change(
    db: AsyncSession,
    organization_id: int,
    target_plan_name: str,
    cycle: str,
) -> PlanChangePreviewResponse:
    """Preview what changing an active subscription to `(plan, cycle)` will charge."""
    if not settings.STRIPE_SECRET_KEY:
        raise HTTPException(503, 'Stripe not configured')

    subscription = await get_organization_subscription(db, organization_id)
    if (
        not subscription
        or not subscription.stripe_managed
        or not is_live_status(subscription.status)
    ):
        raise HTTPException(
            409, 'No active Stripe subscription found to change'
        )

    target_price_id, target_plan, _ = await _resolve_price_and_plan(
        db, None, target_plan_name, cycle
    )

    try:
        stripe_sub = stripe.Subscription.retrieve(
            subscription.stripe_subscription_id
        )
    except stripe.StripeError as exc:
        raise HTTPException(400, f'Stripe error: {exc}')

    items = stripe_sub['items']['data']
    if not items:
        raise HTTPException(409, 'Subscription has no billable items')
    current_item = items[0]
    current_price_id = current_item['price']['id']
    current_amount = current_item['price'].get('unit_amount') or 0
    current_interval = (
        current_item['price'].get('recurring', {}).get('interval', 'month')
    )

    if current_price_id == target_price_id:
        return PlanChangePreviewResponse(
            change='same',
            charge_today_cents=0,
            effective_at=datetime.now(UTC),
        )

    _, period_end = get_subscription_period(stripe_sub)
    effective_period_end = (
        period_end or subscription.current_period_end or datetime.now(UTC)
    )

    target_amount = 0
    if target_plan:
        target_amount = (
            target_plan.price_yearly_usd
            if cycle == 'yearly'
            else target_plan.price_monthly_usd
        )
    else:
        target_amount = settings.STRIPE_PLANS.get(target_price_id, {}).get(
            'price', 0
        )

    target_interval = 'year' if cycle == 'yearly' else 'month'
    is_interval_up = (
        current_interval == 'month'
        and target_interval == 'year'
        and subscription.plan
        and subscription.plan.name == target_plan_name
    )
    is_upgrade = target_amount > current_amount or is_interval_up

    if not is_upgrade:
        return PlanChangePreviewResponse(
            change='downgrade',
            charge_today_cents=0,
            effective_at=effective_period_end,
        )

    charge_today_cents = max(0, target_amount - current_amount)
    try:
        upcoming = stripe.Invoice.create_preview(
            customer=subscription.stripe_customer_id,
            subscription=subscription.stripe_subscription_id,
            subscription_details={
                'items': [{'id': current_item['id'], 'price': target_price_id}],
                'proration_behavior': 'create_prorations',
            },
        )
        charge_today_cents = max(0, int(getattr(upcoming, 'amount_due', 0)))
    except stripe.StripeError:
        pass

    return PlanChangePreviewResponse(
        change='interval_up' if is_interval_up else 'upgrade',
        charge_today_cents=charge_today_cents,
        effective_at=datetime.now(UTC),
    )


async def apply_plan_change(
    db: AsyncSession,
    organization_id: int,
    target_plan_name: str,
    cycle: str,
) -> PlanChangeResponse:
    """Apply an in-place subscription upgrade immediately or schedule a downgrade."""
    preview = await preview_plan_change(
        db, organization_id, target_plan_name, cycle
    )
    subscription = await get_organization_subscription(db, organization_id)
    if not subscription or not subscription.stripe_subscription_id:
        raise HTTPException(
            409, 'No active Stripe subscription found to change'
        )

    target_price_id, target_plan, _ = await _resolve_price_and_plan(
        db, None, target_plan_name, cycle
    )

    try:
        stripe_sub = stripe.Subscription.retrieve(
            subscription.stripe_subscription_id
        )
        items = stripe_sub['items']['data']
        current_item_id = items[0]['id']

        if preview.change == 'same':
            # Clear any scheduled cancellation / scheduled downgrade
            if subscription.cancel_at_period_end:
                stripe.Subscription.modify(
                    subscription.stripe_subscription_id,
                    cancel_at_period_end=False,
                )
            subscription.cancel_at_period_end = False
            subscription.scheduled_plan_name = None
            subscription.scheduled_billing_cycle = None
            subscription.scheduled_change_at = None
            await db.commit()
            return PlanChangeResponse(
                success=True,
                result='same',
                plan=target_plan_name,
                cycle=cycle,  # type: ignore[arg-type]
                cancel_at_period_end=False,
            )

        if preview.change == 'downgrade':
            subscription.scheduled_plan_name = target_plan_name
            subscription.scheduled_billing_cycle = cycle
            subscription.scheduled_change_at = preview.effective_at
            await db.commit()
            return PlanChangeResponse(
                success=True,
                result='scheduled',
                plan=target_plan_name,
                cycle=cycle,  # type: ignore[arg-type]
                cancel_at_period_end=False,
                scheduled_change_at=preview.effective_at,
            )

        updated = stripe.Subscription.modify(
            subscription.stripe_subscription_id,
            items=[{'id': current_item_id, 'price': target_price_id}],
            proration_behavior='create_prorations',
            cancel_at_period_end=False,
        )
    except stripe.StripeError as exc:
        raise HTTPException(400, f'Failed to update subscription: {exc}')

    period_start, period_end = get_subscription_period(updated)
    subscription.status = updated.status
    if target_plan:
        subscription.plan_id = target_plan.id
    if period_start:
        subscription.current_period_start = period_start
    if period_end:
        subscription.current_period_end = period_end
    subscription.cancel_at_period_end = False
    subscription.scheduled_plan_name = None
    subscription.scheduled_billing_cycle = None
    subscription.scheduled_change_at = None
    await db.commit()

    return PlanChangeResponse(
        success=True,
        result='changed',
        plan=target_plan_name,
        cycle=cycle,  # type: ignore[arg-type]
        cancel_at_period_end=False,
    )


async def create_customer_portal_session(
    db: AsyncSession, organization: Organization, return_url: str
) -> CustomerPortalResponse:
    """Create a Stripe customer portal session."""
    if not settings.STRIPE_SECRET_KEY:
        raise HTTPException(503, 'Stripe not configured')

    subscription = await get_organization_subscription(db, organization.id)

    if not subscription or not subscription.stripe_customer_id:
        raise HTTPException(404, 'No active subscription found')

    try:
        session = stripe.billing_portal.Session.create(
            customer=subscription.stripe_customer_id, return_url=return_url
        )

        return CustomerPortalResponse(portal_url=session.url)

    except stripe.StripeError as e:
        raise HTTPException(400, f'Stripe error: {str(e)}')


async def cancel_subscription(
    db: AsyncSession, organization_id: int
) -> CustomerSubscription:
    """Cancel an organization's subscription at period end."""
    subscription = await get_organization_subscription(db, organization_id)

    if not subscription or not subscription.stripe_subscription_id:
        raise HTTPException(404, 'No active subscription found')

    try:
        stripe.Subscription.modify(
            subscription.stripe_subscription_id, cancel_at_period_end=True
        )

        subscription.cancel_at_period_end = True
        subscription.canceled_at = datetime.now(UTC)
        await db.commit()

        return subscription

    except stripe.StripeError as e:
        raise HTTPException(400, f'Stripe error: {str(e)}')


async def get_subscription_usage(
    db: AsyncSession, organization_id: int
) -> SubscriptionUsageResponse:
    """Get organization's subscription usage metrics."""
    subscription = await get_organization_subscription(db, organization_id)

    if not subscription or not subscription.plan:
        raise HTTPException(404, 'No active subscription found')

    plan = subscription.plan

    projects_usage = (
        (subscription.current_projects_count / plan.max_projects * 100)
        if plan.max_projects > 0
        else 0
    )
    users_usage = (
        (subscription.current_users_count / plan.max_users * 100)
        if plan.max_users > 0
        else 0
    )
    storage_usage = (
        (subscription.current_storage_gb / plan.max_storage_gb * 100)
        if plan.max_storage_gb > 0
        else 0
    )

    return SubscriptionUsageResponse(
        organization_id=organization_id,
        plan_name=plan.name,
        plan_display_name=plan.display_name,
        status=subscription.status,
        trial_start=subscription.trial_start,
        trial_end=subscription.trial_end,
        max_projects=plan.max_projects,
        max_users=plan.max_users,
        max_storage_gb=plan.max_storage_gb,
        current_projects=subscription.current_projects_count,
        current_users=subscription.current_users_count,
        current_storage_gb=subscription.current_storage_gb,
        projects_usage_percent=projects_usage,
        users_usage_percent=users_usage,
        storage_usage_percent=storage_usage,
    )


async def _find_subscription_for_event(
    db: AsyncSession,
    stripe_subscription_id: Optional[str],
    stripe_customer_id: Optional[str] = None,
    organization_id: Optional[int] = None,
) -> Optional[CustomerSubscription]:
    if stripe_subscription_id:
        res = await db.execute(
            select(CustomerSubscription).where(
                CustomerSubscription.stripe_subscription_id
                == stripe_subscription_id
            )
        )
        sub = res.scalar_one_or_none()
        if sub:
            return sub

    if organization_id:
        res = await db.execute(
            select(CustomerSubscription).where(
                CustomerSubscription.organization_id == organization_id
            )
        )
        sub = res.scalar_one_or_none()
        if sub:
            return sub

    if stripe_customer_id:
        res = await db.execute(
            select(CustomerSubscription).where(
                CustomerSubscription.stripe_customer_id == stripe_customer_id
            )
        )
        return res.scalar_one_or_none()

    return None


async def handle_checkout_completed(
    db: AsyncSession, session_obj: Any
) -> Optional[str]:
    """Idempotently upsert subscription state from a completed Checkout session."""
    meta = (
        session_obj.get('metadata')
        if isinstance(session_obj, dict)
        else getattr(session_obj, 'metadata', None)
    ) or {}
    org_id_raw = meta.get('organization_id') or meta.get('organizationId')
    if not org_id_raw:
        logger.warning(
            '[Webhook] checkout.session.completed missing organization_id metadata'
        )
        return None
    organization_id = int(org_id_raw)

    stripe_sub_id = stripe_object_id(
        session_obj.get('subscription')
        if isinstance(session_obj, dict)
        else getattr(session_obj, 'subscription', None)
    )
    stripe_customer_id = stripe_object_id(
        session_obj.get('customer')
        if isinstance(session_obj, dict)
        else getattr(session_obj, 'customer', None)
    )
    if not stripe_sub_id:
        return None

    stripe_sub = stripe.Subscription.retrieve(stripe_sub_id)
    period_start, period_end = get_subscription_period(stripe_sub)

    items = stripe_sub.get('items', {}).get('data', [])
    price_id = items[0]['price']['id'] if items else ''
    plan = await get_subscription_plan_by_price_id(db, price_id)
    plan_name = (
        plan.name
        if plan
        else (meta.get('plan_name') or meta.get('planName') or 'starter')
    )
    if not plan:
        plan = await get_subscription_plan_by_name(db, plan_name)

    subscription = await _find_subscription_for_event(
        db, stripe_sub_id, stripe_customer_id, organization_id
    )
    if not subscription:
        subscription = CustomerSubscription(organization_id=organization_id)
        db.add(subscription)

    subscription.plan_id = plan.id if plan else subscription.plan_id
    subscription.stripe_subscription_id = stripe_sub_id
    subscription.stripe_customer_id = stripe_customer_id
    subscription.status = stripe_sub.get('status', 'active')
    subscription.current_period_start = period_start
    subscription.current_period_end = period_end
    subscription.cancel_at_period_end = bool(
        stripe_sub.get('cancel_at_period_end', False)
    )
    if stripe_sub.get('trial_start'):
        subscription.trial_start = datetime.fromtimestamp(
            int(stripe_sub['trial_start']), UTC
        )
    if stripe_sub.get('trial_end'):
        subscription.trial_end = datetime.fromtimestamp(
            int(stripe_sub['trial_end']), UTC
        )

    org_res = await db.execute(
        select(Organization).where(Organization.id == organization_id)
    )
    org = org_res.scalar_one_or_none()
    if org:
        org.plan_name = plan_name
        org.subscription_status = subscription.status
        org.stripe_customer_id = stripe_customer_id
        org.stripe_subscription_id = stripe_sub_id

    await db.commit()
    return plan_name


def _is_stale_event(
    subscription: CustomerSubscription, event_created: Optional[int]
) -> bool:
    if not event_created or not subscription.last_stripe_event_created_at:
        return False
    incoming = datetime.fromtimestamp(int(event_created), UTC)
    existing = subscription.last_stripe_event_created_at
    if existing.tzinfo is None:
        existing = existing.replace(tzinfo=UTC)
    return incoming < existing


async def handle_subscription_created(db: AsyncSession, event: dict):
    """Handle customer.subscription.created webhook event (Basil/Clover safe)."""
    await handle_subscription_updated(db, event)


async def handle_subscription_updated(db: AsyncSession, event: dict):
    """Handle customer.subscription.updated webhook event with monotonicity guard."""
    subscription_data = event['data']['object']
    stripe_subscription_id = stripe_object_id(subscription_data.get('id'))
    stripe_customer_id = stripe_object_id(subscription_data.get('customer'))
    metadata = subscription_data.get('metadata') or {}
    org_id_raw = metadata.get('organization_id') or metadata.get(
        'organizationId'
    )
    organization_id = int(org_id_raw) if org_id_raw else None

    subscription = await _find_subscription_for_event(
        db, stripe_subscription_id, stripe_customer_id, organization_id
    )
    if not subscription:
        return

    event_created = event.get('created')
    if _is_stale_event(subscription, event_created):
        logger.info(
            '[Webhook] Ignoring out-of-order subscription event for %s',
            stripe_subscription_id,
        )
        return

    period_start, period_end = get_subscription_period(subscription_data)
    items = (subscription_data.get('items') or {}).get('data') or []
    price_id = (
        items[0].get('price', {}).get('id', '') if items else ''
    )
    plan = await get_subscription_plan_by_price_id(db, price_id)
    if plan:
        subscription.plan_id = plan.id

    subscription.stripe_subscription_id = stripe_subscription_id
    if stripe_customer_id:
        subscription.stripe_customer_id = stripe_customer_id
    subscription.status = subscription_data['status']
    if period_start:
        subscription.current_period_start = period_start
    if period_end:
        subscription.current_period_end = period_end
    subscription.cancel_at_period_end = bool(
        subscription_data.get('cancel_at_period_end', False)
    )
    if subscription_data.get('trial_start'):
        subscription.trial_start = datetime.fromtimestamp(
            int(subscription_data['trial_start']), UTC
        )
    if subscription_data.get('trial_end'):
        subscription.trial_end = datetime.fromtimestamp(
            int(subscription_data['trial_end']), UTC
        )
    if event_created:
        subscription.last_stripe_event_created_at = datetime.fromtimestamp(
            int(event_created), UTC
        )

    org_res = await db.execute(
        select(Organization).where(
            Organization.id == subscription.organization_id
        )
    )
    org = org_res.scalar_one_or_none()
    if org:
        org.subscription_status = subscription.status
        if plan and is_entitled_status(subscription.status):
            org.plan_name = plan.name

    await db.commit()


async def handle_subscription_deleted(db: AsyncSession, event: dict):
    """Handle customer.subscription.deleted webhook event."""
    subscription_data = event['data']['object']
    stripe_subscription_id = stripe_object_id(subscription_data.get('id'))
    stripe_customer_id = stripe_object_id(subscription_data.get('customer'))

    subscription = await _find_subscription_for_event(
        db, stripe_subscription_id, stripe_customer_id
    )
    if not subscription:
        return

    event_created = event.get('created')
    if _is_stale_event(subscription, event_created):
        return

    subscription.status = 'canceled'
    subscription.canceled_at = datetime.now(UTC)
    subscription.cancel_at_period_end = False
    subscription.scheduled_plan_name = None
    subscription.scheduled_billing_cycle = None
    subscription.scheduled_change_at = None
    if event_created:
        subscription.last_stripe_event_created_at = datetime.fromtimestamp(
            int(event_created), UTC
        )

    org_res = await db.execute(
        select(Organization).where(
            Organization.id == subscription.organization_id
        )
    )
    org = org_res.scalar_one_or_none()
    if org:
        org.subscription_status = 'canceled'

    await db.commit()


async def _upsert_billing_history(
    db: AsyncSession,
    subscription: CustomerSubscription,
    invoice_data: dict,
    *,
    status_value: str,
    amount: int,
    paid_at: Optional[datetime],
) -> BillingHistory:
    """Idempotently create or update a BillingHistory row by stripe_invoice_id."""
    invoice_id = stripe_object_id(invoice_data.get('id'))
    existing = None
    if invoice_id:
        res = await db.execute(
            select(BillingHistory).where(
                BillingHistory.stripe_invoice_id == invoice_id
            )
        )
        existing = res.scalar_one_or_none()

    payment_intent_id = get_payment_intent_id(invoice_data)
    invoice_date = datetime.fromtimestamp(
        int(invoice_data.get('created') or datetime.now(UTC).timestamp()), UTC
    )

    if existing:
        existing.status = status_value
        existing.amount = amount
        existing.paid_at = paid_at or existing.paid_at
        existing.stripe_payment_intent_id = (
            payment_intent_id or existing.stripe_payment_intent_id
        )
        existing.invoice_url = (
            invoice_data.get('hosted_invoice_url') or existing.invoice_url
        )
        existing.invoice_pdf = (
            invoice_data.get('invoice_pdf') or existing.invoice_pdf
        )
        return existing

    record = BillingHistory(
        subscription_id=subscription.id,
        stripe_invoice_id=invoice_id,
        stripe_payment_intent_id=payment_intent_id,
        amount=amount,
        currency=(invoice_data.get('currency') or 'usd').lower(),
        status=status_value,
        invoice_date=invoice_date,
        paid_at=paid_at,
        invoice_url=invoice_data.get('hosted_invoice_url'),
        invoice_pdf=invoice_data.get('invoice_pdf'),
        description=invoice_data.get('description'),
    )
    db.add(record)
    return record


async def handle_invoice_paid(db: AsyncSession, event: dict):
    """Handle invoice.payment_succeeded / invoice.paid idempotently (Basil/Clover safe)."""
    invoice_data = event['data']['object']
    stripe_subscription_id = get_invoice_subscription_id(invoice_data)
    stripe_customer_id = stripe_object_id(invoice_data.get('customer'))

    subscription = await _find_subscription_for_event(
        db, stripe_subscription_id, stripe_customer_id
    )
    if not subscription:
        return

    await _upsert_billing_history(
        db,
        subscription,
        invoice_data,
        status_value='paid',
        amount=int(invoice_data.get('amount_paid') or 0),
        paid_at=get_invoice_paid_at(invoice_data),
    )

    if subscription.status != 'active':
        subscription.status = 'active'

    await db.commit()


async def handle_invoice_payment_failed(db: AsyncSession, event: dict):
    """Handle invoice.payment_failed idempotently (Basil/Clover safe)."""
    invoice_data = event['data']['object']
    stripe_subscription_id = get_invoice_subscription_id(invoice_data)
    stripe_customer_id = stripe_object_id(invoice_data.get('customer'))

    subscription = await _find_subscription_for_event(
        db, stripe_subscription_id, stripe_customer_id
    )
    if not subscription:
        return

    await _upsert_billing_history(
        db,
        subscription,
        invoice_data,
        status_value='failed',
        amount=int(invoice_data.get('amount_due') or 0),
        paid_at=None,
    )
    subscription.status = 'past_due'
    await db.commit()


async def _find_billing_record_for_charge(
    db: AsyncSession, charge_or_dispute: Any
) -> Optional[BillingHistory]:
    payment_intent_id = get_payment_intent_id(charge_or_dispute)
    if payment_intent_id:
        res = await db.execute(
            select(BillingHistory).where(
                BillingHistory.stripe_payment_intent_id == payment_intent_id
            )
        )
        record = res.scalar_one_or_none()
        if record:
            return record

    legacy_invoice_id = get_legacy_charge_invoice_id(charge_or_dispute)
    if legacy_invoice_id:
        res = await db.execute(
            select(BillingHistory).where(
                BillingHistory.stripe_invoice_id == legacy_invoice_id
            )
        )
        return res.scalar_one_or_none()

    return None


async def handle_charge_refunded(db: AsyncSession, event: dict):
    """Mark the corresponding BillingHistory record refunded on charge.refunded."""
    charge = event['data']['object']
    record = await _find_billing_record_for_charge(db, charge)
    if not record:
        logger.info('[Webhook] charge.refunded: no matching billing record')
        return

    record.status = 'refunded'
    await db.commit()


async def handle_charge_dispute(db: AsyncSession, event: dict):
    """Mark the corresponding BillingHistory record disputed on charge.dispute.*."""
    dispute = event['data']['object']
    record = await _find_billing_record_for_charge(db, dispute)
    if not record:
        logger.info('[Webhook] %s: no matching billing record', event['type'])
        return

    record.status = 'disputed'
    await db.commit()


async def claim_webhook_event(
    db: AsyncSession,
    event_id: str,
    event_type: str,
    stripe_created: Optional[int] = None,
) -> Optional[StripeWebhookEvent]:
    """Atomically claim a Stripe webhook event for processing.

    - Already `processed` or currently `processing`: returns `None` (duplicate).
    - Previously `failed`: allows replay and increments `attempts`.
    - New event: inserts row with `status='processing'` and `attempts=1`.
    """
    res = await db.execute(
        select(StripeWebhookEvent).where(
            StripeWebhookEvent.event_id == event_id
        )
    )
    existing = res.scalar_one_or_none()
    if existing:
        if existing.status != 'failed':
            return None
        existing.status = 'processing'
        existing.attempts += 1
        existing.last_error = None
        await db.commit()
        return existing

    record = StripeWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        status='processing',
        attempts=1,
        stripe_created_at=(
            datetime.fromtimestamp(int(stripe_created), UTC)
            if stripe_created
            else None
        ),
    )
    db.add(record)
    await db.commit()
    return record


async def mark_webhook_event_processed(
    db: AsyncSession, record: StripeWebhookEvent
) -> None:
    record.status = 'processed'
    record.processed_at = datetime.now(UTC)
    record.last_error = None
    await db.commit()


async def mark_webhook_event_failed(
    db: AsyncSession, record: StripeWebhookEvent, error: Exception
) -> None:
    record.status = 'failed'
    record.last_error = str(error)[:1000]
    await db.commit()


async def get_billing_history(
    db: AsyncSession, subscription_id: int
) -> list[BillingHistory]:
    """Get billing history for a subscription."""
    result = await db.execute(
        select(BillingHistory)
        .where(BillingHistory.subscription_id == subscription_id)
        .order_by(BillingHistory.invoice_date.desc())
    )
    return list(result.scalars().all())


async def update_customer_billing_info(
    customer_id: str,
    name: Optional[str] = None,
    email: Optional[str] = None,
    tax_id: Optional[str] = None,
    address_line1: Optional[str] = None,
    address_city: Optional[str] = None,
    address_state: Optional[str] = None,
    address_postal_code: Optional[str] = None,
    address_country: Optional[str] = None,
    company_name: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Optional[dict]:
    """Update Stripe customer with billing information."""
    if not settings.STRIPE_SECRET_KEY:
        return None

    try:
        update_data: dict[str, Any] = {}

        if name or company_name:
            update_data['name'] = company_name or name

        if email:
            update_data['email'] = email

        address: dict[str, str] = {}
        if address_line1:
            address['line1'] = address_line1
        if address_city:
            address['city'] = address_city
        if address_state:
            address['state'] = address_state
        if address_postal_code:
            address['postal_code'] = address_postal_code
        if address_country:
            address['country'] = address_country

        if address:
            update_data['address'] = address

        metadata = {
            'tax_id': tax_id or '',
            'company_name': company_name or '',
            'updated_at': datetime.now(UTC).isoformat(),
        }
        if user_id:
            metadata['user_id'] = str(user_id)

        update_data['metadata'] = metadata

        customer = stripe.Customer.modify(customer_id, **update_data)
        return customer

    except stripe.StripeError as e:
        logger.warning(f'Failed to sync billing info to Stripe: {str(e)}')
        return None
