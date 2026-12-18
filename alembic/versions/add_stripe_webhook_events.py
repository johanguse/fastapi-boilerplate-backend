"""Add stripe_webhook_events table and scheduled plan change columns

Revision ID: add_stripe_webhook_events
Revises: merge_add_push_token
Create Date: 2026-12-18

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'add_stripe_webhook_events'
down_revision: Union[str, None] = 'merge_add_push_token'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'stripe_webhook_events',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('event_id', sa.String(length=120), nullable=False),
        sa.Column('event_type', sa.String(length=120), nullable=False),
        sa.Column(
            'status',
            sa.String(length=20),
            nullable=False,
            server_default='received',
        ),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column(
            'stripe_created_at', sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        'ix_stripe_webhook_events_event_id',
        'stripe_webhook_events',
        ['event_id'],
        unique=True,
    )
    op.create_index(
        'ix_stripe_webhook_events_status',
        'stripe_webhook_events',
        ['status'],
    )

    op.add_column(
        'customer_subscriptions',
        sa.Column('scheduled_plan_name', sa.String(length=50), nullable=True),
    )
    op.add_column(
        'customer_subscriptions',
        sa.Column(
            'scheduled_billing_cycle', sa.String(length=20), nullable=True
        ),
    )
    op.add_column(
        'customer_subscriptions',
        sa.Column(
            'scheduled_change_at', sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.add_column(
        'customer_subscriptions',
        sa.Column(
            'last_stripe_event_created_at',
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column('customer_subscriptions', 'last_stripe_event_created_at')
    op.drop_column('customer_subscriptions', 'scheduled_change_at')
    op.drop_column('customer_subscriptions', 'scheduled_billing_cycle')
    op.drop_column('customer_subscriptions', 'scheduled_plan_name')
    op.drop_index(
        'ix_stripe_webhook_events_status', table_name='stripe_webhook_events'
    )
    op.drop_index(
        'ix_stripe_webhook_events_event_id', table_name='stripe_webhook_events'
    )
    op.drop_table('stripe_webhook_events')
