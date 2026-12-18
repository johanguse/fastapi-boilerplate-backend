"""Stripe API version-agnostic payload helpers (supports pre- and post-Basil/Clover)."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

PERIOD_BILLING_REASONS = frozenset({'subscription_create', 'subscription_cycle'})


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def stripe_object_id(value: Any) -> Optional[str]:
    """Extract a Stripe string ID from either a string or an expanded object."""
    if isinstance(value, str):
        return value
    if value is None:
        return None
    obj_id = _get(value, 'id')
    return obj_id if isinstance(obj_id, str) else None


def get_invoice_subscription_id(invoice: Any) -> Optional[str]:
    """Resolve the subscription ID for an invoice across Stripe API versions.

    Basil (`2025-03-31`) and later moved `invoice.subscription` onto
    `invoice.parent.subscription_details.subscription`.
    """
    if invoice is None:
        return None

    legacy = stripe_object_id(_get(invoice, 'subscription'))
    if legacy:
        return legacy

    parent = _get(invoice, 'parent')
    if _get(parent, 'type') != 'subscription_details':
        return None
    sub_details = _get(parent, 'subscription_details')
    return stripe_object_id(_get(sub_details, 'subscription'))


def get_subscription_period(
    subscription: Any,
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Resolve `(current_period_start, current_period_end)` across Stripe versions.

    Basil (`2025-03-31`) removed top-level `current_period_start` /
    `current_period_end` from Subscription and placed them on each item in
    `items.data`. Returns the widest span (min start, max end), falling back
    to top-level legacy fields when present.
    """
    if subscription is None:
        return None, None

    starts: list[int] = []
    ends: list[int] = []

    items = _get(subscription, 'items')
    data = _get(items, 'data') if items is not None else None
    if isinstance(data, list):
        for item in data:
            item_start = _get(item, 'current_period_start')
            item_end = _get(item, 'current_period_end')
            if isinstance(item_start, (int, float)):
                starts.append(int(item_start))
            if isinstance(item_end, (int, float)):
                ends.append(int(item_end))

    top_start = _get(subscription, 'current_period_start')
    top_end = _get(subscription, 'current_period_end')
    if isinstance(top_start, (int, float)):
        starts.append(int(top_start))
    if isinstance(top_end, (int, float)):
        ends.append(int(top_end))

    start_dt = datetime.fromtimestamp(min(starts), UTC) if starts else None
    end_dt = datetime.fromtimestamp(max(ends), UTC) if ends else None
    return start_dt, end_dt


def _invoice_lines(invoice: Any) -> list[Any]:
    lines = _get(invoice, 'lines')
    data = _get(lines, 'data') if lines is not None else None
    return data if isinstance(data, list) else []


def _line_is_proration(line: Any) -> bool:
    if _get(line, 'proration') is True:
        return True
    parent = _get(line, 'parent')
    if parent is None:
        return False
    sub_item = _get(parent, 'subscription_item_details')
    inv_item = _get(parent, 'invoice_item_details')
    return (
        _get(sub_item, 'proration') is True
        or _get(inv_item, 'proration') is True
    )


def _invoice_line_price_id(line: Any) -> Optional[str]:
    pricing = _get(line, 'pricing')
    price_details = _get(pricing, 'price_details') if pricing else None
    modern = stripe_object_id(_get(price_details, 'price'))
    if modern:
        return modern
    return stripe_object_id(_get(line, 'price'))


@dataclass(frozen=True)
class InvoicePeriod:
    start: datetime
    end: datetime
    grants_period: bool


def get_invoice_period(invoice: Any) -> Optional[InvoicePeriod]:
    """Read the service period an invoice paid for from its first non-proration line."""
    reason = _get(invoice, 'billing_reason')
    for line in _invoice_lines(invoice):
        if _line_is_proration(line):
            continue
        period = _get(line, 'period')
        start = _get(period, 'start')
        end = _get(period, 'end')
        if (
            isinstance(start, (int, float))
            and isinstance(end, (int, float))
            and end > start
        ):
            grants = (
                reason in PERIOD_BILLING_REASONS
                or reason == 'subscription_update'
            )
            return InvoicePeriod(
                start=datetime.fromtimestamp(int(start), UTC),
                end=datetime.fromtimestamp(int(end), UTC),
                grants_period=grants,
            )
    return None


def get_proration_prices(invoice: Any) -> Optional[tuple[str, str]]:
    """Return `(from_price_id, to_price_id)` for a proration upgrade invoice."""
    prorations = [
        line for line in _invoice_lines(invoice) if _line_is_proration(line)
    ]
    from_line = next(
        (line for line in prorations if (_get(line, 'amount') or 0) < 0), None
    )
    to_line = next(
        (line for line in prorations if (_get(line, 'amount') or 0) > 0), None
    )
    from_id = _invoice_line_price_id(from_line) if from_line else None
    to_id = _invoice_line_price_id(to_line) if to_line else None
    if from_id and to_id:
        return from_id, to_id
    return None


def get_invoice_paid_at(invoice: Any) -> datetime:
    """Return when an invoice was paid, falling back to its created timestamp."""
    transitions = _get(invoice, 'status_transitions')
    paid_at = _get(transitions, 'paid_at')
    if isinstance(paid_at, (int, float)):
        return datetime.fromtimestamp(int(paid_at), UTC)
    created = _get(invoice, 'created')
    if isinstance(created, (int, float)):
        return datetime.fromtimestamp(int(created), UTC)
    return datetime.now(UTC)


def get_payment_intent_id(value: Any) -> Optional[str]:
    """Extract `payment_intent` ID from a charge, invoice, or dispute."""
    return stripe_object_id(_get(value, 'payment_intent'))


def get_legacy_charge_invoice_id(charge: Any) -> Optional[str]:
    """Fallback for pre-Basil charge payloads carrying `charge.invoice`."""
    return stripe_object_id(_get(charge, 'invoice'))
