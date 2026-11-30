"""duplicate active plans migration

Revision ID: 031_duplicate_active_plans
Revises: 030_subscription_access_plans
Create Date: 2026-11-30 16:50:00.000000
"""

# revision identifiers, used by Alembic.
revision = "031_duplicate_active_plans"
down_revision = "030_subscription_access_plans"
branch_labels = None
depends_on = None

from alembic import op
import sqlalchemy as sa

# import the consolidation function
from app.services.subscription_service import consolidate_all_duplicate_active_plans


def upgrade() -> None:
    """Run consolidation of duplicate active plans.

    This migration will scan existing UserSubscription records and ensure that
    each user/merchant has at most one active feature plan, canceling any lower-
    priced duplicates and applying entitlements accordingly.
    """
    # Use the application session to perform the operation.
    consolidate_all_duplicate_active_plans()


def downgrade() -> None:
    """No automatic downgrade.

    Reverting this migration would require restoring cancelled subscriptions,
    which is not straightforward. Developers should handle manual rollback if
    needed.
    """
    pass
