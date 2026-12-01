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

def upgrade() -> None:
    """Keep the migration database-only and safe to run during deployment.

    The original data cleanup depended on an application service and could
    cancel existing subscriptions across the database. Defer that cleanup to
    a separately reviewed operation instead of performing it during upgrade.
    """
    pass


def downgrade() -> None:
    """No automatic downgrade.

    Reverting this migration would require restoring cancelled subscriptions,
    which is not straightforward. Developers should handle manual rollback if
    needed.
    """
    pass
