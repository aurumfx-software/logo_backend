"""Add cash in hand registration options.

Revision ID: 032_cash_in_hand_registration
Revises: 031_duplicate_active_plans
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "032_cash_in_hand_registration"
down_revision: Union[str, None] = "031_duplicate_active_plans"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("cash_in_hand", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "merchant_profiles",
        sa.Column("accepts_cash_in_hand", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("merchant_profiles", "accepts_cash_in_hand")
    op.drop_column("users", "cash_in_hand")
