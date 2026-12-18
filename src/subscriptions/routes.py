"""API routes for subscription management."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi_pagination import Page
from fastapi_pagination.ext.sqlalchemy import paginate
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.models import User
from src.common.security import get_current_active_user
from src.common.session import get_async_session
from src.organizations.service import get_organization, is_org_admin
from src.subscriptions.models import BillingHistory
from src.subscriptions.schemas import (
    BillingHistoryResponse,
    CheckoutSessionCreate,
    CheckoutSessionResponse,
    CustomerPortalResponse,
    CustomerSubscriptionResponse,
    PlanChangePreviewResponse,
    PlanChangeRequest,
    PlanChangeResponse,
    SubscriptionPlanResponse,
    SubscriptionUsageResponse,
    VerifyCheckoutRequest,
    VerifyCheckoutResponse,
)
from src.subscriptions.service import (
    apply_plan_change,
    cancel_subscription,
    create_checkout_session,
    create_customer_portal_session,
    get_organization_subscription,
    get_subscription_plans,
    get_subscription_usage,
    preview_plan_change,
    verify_checkout_session,
)

router = APIRouter()


@router.get('/plans', response_model=list[SubscriptionPlanResponse])
async def list_subscription_plans(
    db: AsyncSession = Depends(get_async_session),
    active_only: bool = True,
):
    """Get all available subscription plans."""
    plans = await get_subscription_plans(db, active_only=active_only)
    return plans


@router.post(
    '/organizations/{organization_id}/checkout',
    response_model=CheckoutSessionResponse,
)
async def create_subscription_checkout(
    organization_id: int,
    checkout_data: CheckoutSessionCreate,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Create a Stripe checkout session for subscribing to a plan."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can manage subscriptions'
        )

    return await create_checkout_session(
        db,
        organization,
        price_id=checkout_data.price_id,
        success_url=checkout_data.success_url,
        cancel_url=checkout_data.cancel_url,
        plan=checkout_data.plan,
        cycle=checkout_data.cycle,
        return_to=checkout_data.return_to,
        promotion_code=checkout_data.promotion_code,
        customer_email=current_user.email,
    )


@router.post(
    '/organizations/{organization_id}/verify-checkout',
    response_model=VerifyCheckoutResponse,
)
async def verify_organization_checkout(
    organization_id: int,
    payload: VerifyCheckoutRequest,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Verify a completed Stripe Checkout session immediately on return."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can verify checkout sessions'
        )

    session_id, plan_name = await verify_checkout_session(
        db, organization_id, payload.session_id
    )
    return VerifyCheckoutResponse(
        success=True, plan=plan_name, session_id=session_id
    )


@router.post(
    '/organizations/{organization_id}/change-plan/preview',
    response_model=PlanChangePreviewResponse,
)
async def preview_organization_plan_change(
    organization_id: int,
    payload: PlanChangeRequest,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Preview proration charges and effective date before switching plans."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can change subscription plans'
        )

    return await preview_plan_change(
        db, organization_id, payload.plan, payload.cycle
    )


@router.post(
    '/organizations/{organization_id}/change-plan',
    response_model=PlanChangeResponse,
)
async def change_organization_plan(
    organization_id: int,
    payload: PlanChangeRequest,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Apply an in-place upgrade immediately or schedule a downgrade."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can change subscription plans'
        )

    return await apply_plan_change(
        db, organization_id, payload.plan, payload.cycle
    )


@router.get(
    '/organizations/{organization_id}/subscription',
    response_model=CustomerSubscriptionResponse,
)
async def get_organization_subscription_details(
    organization_id: int,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get organization's current subscription details."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    subscription = await get_organization_subscription(db, organization_id)
    if not subscription:
        raise HTTPException(404, 'No subscription found')

    return subscription


@router.post(
    '/organizations/{organization_id}/portal',
    response_model=CustomerPortalResponse,
)
async def get_customer_portal(
    organization_id: int,
    return_url: str,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get Stripe customer portal URL for managing billing."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can access billing portal'
        )

    return await create_customer_portal_session(db, organization, return_url)


@router.post(
    '/organizations/{organization_id}/cancel',
    response_model=CustomerSubscriptionResponse,
)
async def cancel_organization_subscription(
    organization_id: int,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Cancel organization's subscription (at end of billing period)."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can cancel subscriptions'
        )

    return await cancel_subscription(db, organization_id)


@router.get(
    '/organizations/{organization_id}/usage',
    response_model=SubscriptionUsageResponse,
)
async def get_organization_usage(
    organization_id: int,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get organization's subscription usage metrics."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    return await get_subscription_usage(db, organization_id)


@router.get(
    '/organizations/{organization_id}/billing-history',
    response_model=Page[BillingHistoryResponse],
)
async def get_organization_billing_history(
    organization_id: int,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get organization's billing history."""
    organization = await get_organization(db, organization_id)
    if not organization:
        raise HTTPException(404, 'Organization not found')

    if not await is_org_admin(db, organization, current_user):
        raise HTTPException(
            403, 'Only organization admins can view billing history'
        )

    subscription = await get_organization_subscription(db, organization_id)
    if not subscription:
        raise HTTPException(404, 'No subscription found')

    return await paginate(
        db,
        select(BillingHistory)
        .where(BillingHistory.subscription_id == subscription.id)
        .order_by(BillingHistory.invoice_date.desc()),
    )
