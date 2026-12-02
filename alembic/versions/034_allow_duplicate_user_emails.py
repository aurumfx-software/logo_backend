"""Allow duplicate user email addresses.

Revision ID: 034_allow_duplicate_user_emails
Revises: 033_merge_migration_heads
"""
from typing import Sequence, Union

from alembic import op

revision: str = "034_allow_duplicate_user_emails"
down_revision: Union[str, None] = "033_merge_migration_heads"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_users_email", table_name="users")
    op.create_index("ix_users_email", "users", ["email"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_users_email", table_name="users")
    op.create_index("ix_users_email", "users", ["email"], unique=True)
