"""Pydantic schemas for subscription API."""

import re
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

RELATIVE_PATH_RE = re.compile(r'^/(?!/)')
PROMO_CODE_RE = re.compile(r'^[a-zA-Z0-9_-]{2,64}$')


class SubscriptionPlanBase(BaseModel):
    """Base subscription plan schema."""

    name: str = Field(..., max_length=50)
    display_name: str = Field(..., max_length=100)
    description: Optional[str] = None
    price_monthly_usd: int = Field(..., ge=0, description='Price in cents')
    price_yearly_usd: int = Field(..., ge=0, description='Price in cents')
    max_projects: int = Field(default=1, ge=1)
    max_users: int = Field(default=1, ge=1)
    max_storage_gb: int = Field(default=1, ge=1)
    features: dict = Field(default_factory=dict)


class SubscriptionPlanCreate(SubscriptionPlanBase):
    """Schema for creating a subscription plan."""

    stripe_price_id_monthly: Optional[str] = None
    stripe_price_id_yearly: Optional[str] = None
    stripe_product_id: Optional[str] = None


class SubscriptionPlanResponse(SubscriptionPlanBase):
    """Response schema for subscription plan."""

    id: int
    stripe_price_id_monthly: Optional[str] = None
    stripe_price_id_yearly: Optional[str] = None
    stripe_product_id: Optional[str] = None
    is_active: bool
    sort_order: int
    created_at: datetime

    # Multi-currency pricing
    price_monthly_eur: Optional[int] = None
    price_yearly_eur: Optional[int] = None
    price_monthly_gbp: Optional[int] = None
    price_yearly_gbp: Optional[int] = None
    price_monthly_brl: Optional[int] = None
    price_yearly_brl: Optional[int] = None

    class Config:
        from_attributes = True


class CustomerSubscriptionBase(BaseModel):
    """Base customer subscription schema."""

    status: str = Field(default='inactive')
    cancel_at_period_end: bool = False


class CustomerSubscriptionCreate(BaseModel):
    """Schema for creating a subscription."""

    organization_id: int
    plan_id: int
    price_id: str = Field(..., description='Stripe price ID')


class CustomerSubscriptionResponse(CustomerSubscriptionBase):
    """Response schema for customer subscription."""

    id: int
    organization_id: int
    plan_id: Optional[int] = None
    stripe_customer_id: Optional[str] = None
    stripe_subscription_id: Optional[str] = None
    stripe_managed: bool = False
    current_period_start: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    canceled_at: Optional[datetime] = None
    trial_start: Optional[datetime] = None
    trial_end: Optional[datetime] = None
    scheduled_plan_name: Optional[str] = None
    scheduled_billing_cycle: Optional[str] = None
    scheduled_change_at: Optional[datetime] = None
    current_users_count: int
    current_projects_count: int
    current_storage_gb: int
    created_at: datetime
    updated_at: datetime

    # Include plan details
    plan: Optional[SubscriptionPlanResponse] = None

    class Config:
        from_attributes = True


class BillingHistoryResponse(BaseModel):
    """Response schema for billing history."""

    id: int
    subscription_id: int
    stripe_invoice_id: Optional[str] = None
    stripe_payment_intent_id: Optional[str] = None
    amount: int
    currency: str
    status: str
    invoice_date: datetime
    paid_at: Optional[datetime] = None
    invoice_url: Optional[str] = None
    invoice_pdf: Optional[str] = None
    description: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class CheckoutSessionCreate(BaseModel):
    """Schema for creating a Stripe checkout session.

    Accepts either an explicit `price_id` or `(plan, cycle)` resolved against
    configured plans; validates `return_to` as a safe relative path and
    optional `promotion_code`.
    """

    price_id: Optional[str] = Field(None, description='Stripe price ID')
    plan: Optional[str] = Field(None, description='Plan name (e.g. pro)')
    cycle: Literal['monthly', 'yearly'] = 'monthly'
    return_to: Optional[str] = Field(
        None, description='Same-origin relative path to return to'
    )
    promotion_code: Optional[str] = Field(
        None, description='Optional Stripe promotion code or coupon ID'
    )
    success_url: Optional[str] = Field(
        None, description='Optional legacy redirect URL on success'
    )
    cancel_url: Optional[str] = Field(
        None, description='Optional legacy redirect URL on cancel'
    )

    @field_validator('return_to')
    @classmethod
    def validate_return_to(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not RELATIVE_PATH_RE.match(value) or '\\' in value:
            raise ValueError('return_to must be a safe relative path')
        return value

    @field_validator('promotion_code')
    @classmethod
    def validate_promo(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if not PROMO_CODE_RE.match(trimmed):
            raise ValueError('Invalid promotion code format')
        return trimmed

    @model_validator(mode='after')
    def require_price_or_plan(self) -> 'CheckoutSessionCreate':
        if not self.price_id and not self.plan:
            raise ValueError('Either price_id or plan is required')
        return self


class CheckoutSessionResponse(BaseModel):
    """Response schema for checkout session."""

    session_id: str
    checkout_url: str


class VerifyCheckoutRequest(BaseModel):
    """Request schema for verifying a returning Stripe Checkout session."""

    session_id: str = Field(..., min_length=1)


class VerifyCheckoutResponse(BaseModel):
    """Response schema for verified Checkout session."""

    success: bool
    plan: Optional[str] = None
    session_id: str


class PlanChangeRequest(BaseModel):
    """Request schema for previewing or applying an in-place plan change."""

    plan: str = Field(..., min_length=1, max_length=50)
    cycle: Literal['monthly', 'yearly'] = 'monthly'


class PlanChangePreviewResponse(BaseModel):
    """Response schema describing what a plan change will do before confirming."""

    change: Literal['upgrade', 'interval_up', 'downgrade', 'same']
    charge_today_cents: int
    effective_at: datetime


class PlanChangeResponse(BaseModel):
    """Response schema after applying or scheduling a plan change."""

    success: bool
    result: Literal['changed', 'scheduled', 'payment_pending', 'same']
    plan: str
    cycle: Literal['monthly', 'yearly']
    cancel_at_period_end: bool = False
    scheduled_change_at: Optional[datetime] = None


class CustomerPortalResponse(BaseModel):
    """Response schema for customer portal."""

    portal_url: str


class SubscriptionUsageResponse(BaseModel):
    """Response schema for subscription usage metrics."""

    organization_id: int
    plan_name: str
    plan_display_name: Optional[str] = None
    status: Optional[str] = None
    trial_start: Optional[datetime] = None
    trial_end: Optional[datetime] = None
    max_projects: int
    max_users: int
    max_storage_gb: int
    current_projects: int
    current_users: int
    current_storage_gb: int
    projects_usage_percent: float
    users_usage_percent: float
    storage_usage_percent: float
