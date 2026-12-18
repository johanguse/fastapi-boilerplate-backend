"""Centralized Stripe subscription entitlement & live-status definitions."""

from typing import Optional

# Statuses that actively entitle an organization to its paid plan features.
ENTITLED_SUBSCRIPTION_STATUSES: frozenset[str] = frozenset({
    'active',
    'trialing',
})

# Statuses indicating the organization already has a live Stripe subscription
# (blocks creating a duplicate concurrent checkout).
LIVE_SUBSCRIPTION_STATUSES: frozenset[str] = frozenset({
    'active',
    'trialing',
    'past_due',
})


def is_entitled_status(status: Optional[str]) -> bool:
    """Return True if a subscription in this status grants paid entitlements."""
    return bool(status and status in ENTITLED_SUBSCRIPTION_STATUSES)


def is_live_status(status: Optional[str]) -> bool:
    """Return True if this status means a live Stripe subscription already exists."""
    return bool(status and status in LIVE_SUBSCRIPTION_STATUSES)
