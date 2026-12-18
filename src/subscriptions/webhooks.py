"""Stripe webhook handler with atomic deduplication and retryable error propagation."""

import logging

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.config import settings
from src.common.session import get_async_session
from src.subscriptions.service import (
    claim_webhook_event,
    handle_charge_dispute,
    handle_charge_refunded,
    handle_checkout_completed,
    handle_invoice_paid,
    handle_invoice_payment_failed,
    handle_subscription_created,
    handle_subscription_deleted,
    handle_subscription_updated,
    mark_webhook_event_failed,
    mark_webhook_event_processed,
)

router = APIRouter()
logger = logging.getLogger(__name__)


async def process_stripe_event(db: AsyncSession, event: dict) -> str:
    """Process a verified Stripe webhook event idempotently.

    Returns `'duplicate'` when already processed/in-flight, or `'processed'`.
    Re-raises handler errors after recording `'failed'` so Stripe retries.
    """
    event_id = event['id']
    event_type = event['type']
    event_created = event.get('created')

    claimed = await claim_webhook_event(
        db, event_id, event_type, stripe_created=event_created
    )
    if claimed is None:
        logger.info('Ignoring duplicate Stripe webhook event %s', event_id)
        return 'duplicate'

    try:
        if event_type == 'checkout.session.completed':
            session_obj = event['data']['object']
            if session_obj.get('mode') == 'subscription':
                await handle_checkout_completed(db, session_obj)

        elif event_type == 'customer.subscription.created':
            await handle_subscription_created(db, event)

        elif event_type == 'customer.subscription.updated':
            await handle_subscription_updated(db, event)

        elif event_type == 'customer.subscription.deleted':
            await handle_subscription_deleted(db, event)

        elif event_type in {'invoice.payment_succeeded', 'invoice.paid'}:
            await handle_invoice_paid(db, event)

        elif event_type == 'invoice.payment_failed':
            await handle_invoice_payment_failed(db, event)

        elif event_type == 'charge.refunded':
            await handle_charge_refunded(db, event)

        elif event_type in {
            'charge.dispute.created',
            'charge.dispute.funds_withdrawn',
        }:
            await handle_charge_dispute(db, event)

        else:
            logger.info('Unhandled Stripe webhook event type: %s', event_type)

        await mark_webhook_event_processed(db, claimed)
        return 'processed'

    except Exception as exc:
        logger.error(
            'Error processing Stripe webhook %s (%s): %s',
            event_id,
            event_type,
            exc,
        )
        await mark_webhook_event_failed(db, claimed, exc)
        raise


@router.post('/stripe')
async def stripe_webhook(
    request: Request, db: AsyncSession = Depends(get_async_session)
):
    """Handle verified Stripe webhook events with deduplication."""
    payload = await request.body()
    sig_header = request.headers.get('stripe-signature')

    if not settings.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(503, 'Stripe webhook secret not configured')
    if not sig_header:
        raise HTTPException(400, 'Missing stripe-signature header')

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WEBHOOK_SECRET
        )
    except ValueError:
        logger.error('Invalid webhook payload')
        raise HTTPException(400, 'Invalid payload')
    except stripe.SignatureVerificationError:
        logger.error('Invalid webhook signature')
        raise HTTPException(400, 'Invalid signature')

    try:
        outcome = await process_stripe_event(db, event)
    except Exception:
        # Return 500 so Stripe retries transient failures rather than silently dropping them
        raise HTTPException(500, 'Webhook processing failed')

    if outcome == 'duplicate':
        return {'received': True, 'duplicate': True}
    return {'received': True, 'status': 'success'}
