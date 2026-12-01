"""Merge the merchant password and main schema migration branches.

Revision ID: 033_merge_migration_heads
Revises: 006_merchant_password, 032_cash_in_hand_registration
"""
from typing import Sequence, Union


revision: str = "033_merge_migration_heads"
down_revision: Union[str, tuple[str, str], None] = (
    "006_merchant_password",
    "032_cash_in_hand_registration",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Both branches contain their own schema changes; this revision only joins them.
    pass


def downgrade() -> None:
    # Keep the merged migration graph intact on downgrade.
    pass
