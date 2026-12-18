"""Unit tests for Stripe Basil/Clover helpers and subscription status utilities."""

from datetime import UTC, datetime

import pytest

from src.subscriptions.stripe_helpers import (
    get_invoice_paid_at,
    get_invoice_period,
    get_invoice_subscription_id,
    get_legacy_charge_invoice_id,
    get_payment_intent_id,
    get_proration_prices,
    get_subscription_period,
)
from src.subscriptions.subscription_status import (
    is_entitled_status,
    is_live_status,
)


def test_subscription_period_reads_clover_item_periods():
    sub = {
        'items': {
            'data': [
                {'current_period_start': 1700000000, 'current_period_end': 1702592000},
                {'current_period_start': 1699900000, 'current_period_end': 1703000000},
            ]
        }
    }
    start, end = get_subscription_period(sub)
    assert start == datetime.fromtimestamp(1699900000, UTC)
    assert end == datetime.fromtimestamp(1703000000, UTC)


def test_subscription_period_falls_back_to_legacy_top_level_fields():
    sub = {'current_period_start': 1700000000, 'current_period_end': 1702592000}
    start, end = get_subscription_period(sub)
    assert start == datetime.fromtimestamp(1700000000, UTC)
    assert end == datetime.fromtimestamp(1702592000, UTC)


def test_invoice_subscription_id_supports_basil_parent_shape():
    basil_invoice = {
        'parent': {
            'type': 'subscription_details',
            'subscription_details': {'subscription': 'sub_basil_123'},
        }
    }
    assert get_invoice_subscription_id(basil_invoice) == 'sub_basil_123'

    legacy_invoice = {'subscription': 'sub_legacy_456'}
    assert get_invoice_subscription_id(legacy_invoice) == 'sub_legacy_456'

    expanded_invoice = {'subscription': {'id': 'sub_expanded_789'}}
    assert get_invoice_subscription_id(expanded_invoice) == 'sub_expanded_789'


def test_invoice_period_and_proration_prices():
    invoice = {
        'billing_reason': 'subscription_cycle',
        'lines': {
            'data': [
                {
                    'proration': True,
                    'amount': -500,
                    'pricing': {'price_details': {'price': 'price_old'}},
                    'period': {'start': 1700000000, 'end': 1701000000},
                },
                {
                    'parent': {'subscription_item_details': {'proration': True}},
                    'amount': 1500,
                    'pricing': {'price_details': {'price': 'price_new'}},
                    'period': {'start': 1700000000, 'end': 1701000000},
                },
                {
                    'proration': False,
                    'amount': 2900,
                    'period': {'start': 1702000000, 'end': 1704592000},
                },
            ]
        },
        'status_transitions': {'paid_at': 1702000050},
    }

    period = get_invoice_period(invoice)
    assert period is not None
    assert period.grants_period is True
    assert period.start == datetime.fromtimestamp(1702000000, UTC)
    assert period.end == datetime.fromtimestamp(1704592000, UTC)

    assert get_proration_prices(invoice) == ('price_old', 'price_new')
    assert get_invoice_paid_at(invoice) == datetime.fromtimestamp(1702000050, UTC)


def test_charge_payment_intent_and_legacy_invoice_helpers():
    charge = {'payment_intent': {'id': 'pi_123'}, 'invoice': 'in_456'}
    assert get_payment_intent_id(charge) == 'pi_123'
    assert get_legacy_charge_invoice_id(charge) == 'in_456'


@pytest.mark.parametrize(
    ('status', 'entitled', 'live'),
    [
        ('active', True, True),
        ('trialing', True, True),
        ('past_due', False, True),
        ('canceled', False, False),
        ('unpaid', False, False),
        ('incomplete', False, False),
        (None, False, False),
    ],
)
def test_subscription_status_helpers(status, entitled, live):
    assert is_entitled_status(status) is entitled
    assert is_live_status(status) is live
