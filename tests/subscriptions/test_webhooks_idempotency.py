"""Integration tests for Stripe webhook deduplication, idempotency, refunds & checkout guard."""

from unittest.mock import patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.common.database import Base
from src.organizations.models import Organization
from src.subscriptions.models import (
    BillingHistory,
    CustomerSubscription,
    StripeWebhookEvent,
    SubscriptionPlan,
)
from src.subscriptions.service import create_checkout_session
from src.subscriptions.webhooks import process_stripe_event


@pytest_asyncio.fixture
async def sqlite_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_webhook_deduplication_and_idempotent_invoice_and_refund(
    sqlite_session,
):
    org = Organization(name='Acme Corp', slug='acme-corp')
    plan = SubscriptionPlan(
        name='pro',
        display_name='Pro',
        stripe_price_id_monthly='price_pro_m',
        price_monthly_usd=2900,
        price_yearly_usd=29000,
    )
    sqlite_session.add_all([org, plan])
    await sqlite_session.flush()

    sub = CustomerSubscription(
        organization_id=org.id,
        plan_id=plan.id,
        stripe_customer_id='cus_123',
        stripe_subscription_id='sub_123',
        status='trialing',
    )
    sqlite_session.add(sub)
    await sqlite_session.commit()

    invoice_event = {
        'id': 'evt_inv_001',
        'type': 'invoice.payment_succeeded',
        'created': 1700000100,
        'data': {
            'object': {
                'id': 'in_001',
                'customer': 'cus_123',
                'payment_intent': 'pi_001',
                'amount_paid': 2900,
                'currency': 'usd',
                'created': 1700000100,
                'parent': {
                    'type': 'subscription_details',
                    'subscription_details': {'subscription': 'sub_123'},
                },
            }
        },
    }

    # First delivery processes and records billing history
    first = await process_stripe_event(sqlite_session, invoice_event)
    assert first == 'processed'

    # Second delivery with same event_id is ignored as duplicate
    second = await process_stripe_event(sqlite_session, invoice_event)
    assert second == 'duplicate'

    rows = (await sqlite_session.execute(select(BillingHistory))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 'paid'
    assert rows[0].stripe_invoice_id == 'in_001'

    # Refund event updates billing history status to 'refunded'
    refund_event = {
        'id': 'evt_ref_001',
        'type': 'charge.refunded',
        'created': 1700000200,
        'data': {'object': {'payment_intent': 'pi_001'}},
    }
    assert await process_stripe_event(sqlite_session, refund_event) == 'processed'

    await sqlite_session.refresh(rows[0])
    assert rows[0].status == 'refunded'


@pytest.mark.asyncio
async def test_failed_webhook_can_be_replayed(sqlite_session):
    bad_event = {
        'id': 'evt_fail_001',
        'type': 'customer.subscription.updated',
        'created': 1700000100,
        'data': {'object': {'id': 'sub_boom'}},
    }

    with patch(
        'src.subscriptions.webhooks.handle_subscription_updated',
        side_effect=RuntimeError('transient db error'),
    ):
        with pytest.raises(RuntimeError):
            await process_stripe_event(sqlite_session, bad_event)

    ledger = (
        await sqlite_session.execute(
            select(StripeWebhookEvent).where(
                StripeWebhookEvent.event_id == 'evt_fail_001'
            )
        )
    ).scalar_one()
    assert ledger.status == 'failed'
    assert ledger.attempts == 1

    # Replay succeeds and marks event processed
    with patch('src.subscriptions.webhooks.handle_subscription_updated'):
        outcome = await process_stripe_event(sqlite_session, bad_event)
    assert outcome == 'processed'
    await sqlite_session.refresh(ledger)
    assert ledger.status == 'processed'
    assert ledger.attempts == 2


@pytest.mark.asyncio
async def test_checkout_blocks_duplicate_live_subscription(
    sqlite_session, monkeypatch
):
    from src.common.config import settings

    monkeypatch.setattr(settings, 'STRIPE_SECRET_KEY', 'sk_test_fake')

    org = Organization(name='Live Org', slug='live-org')
    sqlite_session.add(org)
    await sqlite_session.flush()

    sub = CustomerSubscription(
        organization_id=org.id,
        stripe_customer_id='cus_live',
        stripe_subscription_id='sub_live',
        status='active',
    )
    sqlite_session.add(sub)
    await sqlite_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        await create_checkout_session(
            sqlite_session, org, plan='pro', cycle='monthly'
        )
    assert exc_info.value.status_code == 409
