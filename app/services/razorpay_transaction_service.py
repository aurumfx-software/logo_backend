from datetime import datetime, timezone
from typing import Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, joinedload

from app.db.models.merchant import MerchantProfile
from app.db.models.user import User
from app.db.models.wallet import WalletTopupOrder, WalletTopupStatus
from app.schemas.wallet_payment import RazorpayTransactionItem


class RazorpayTransactionService:
    @staticmethod
    def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @staticmethod
    def _payment_type_expression():
        return case(
            (
                or_(
                    WalletTopupOrder.failure_reason.ilike("SUBSCRIPTION%"),
                    WalletTopupOrder.receipt.like("SUB-%"),
                ),
                "SUBSCRIPTION",
            ),
            else_="WALLET_TOPUP",
        )

    @staticmethod
    def list_transactions(
        db: Session,
        page: int = 1,
        page_size: int = 20,
        payment_type: Optional[str] = None,
        transaction_status: Optional[WalletTopupStatus] = None,
        search: Optional[str] = None,
        created_from: Optional[datetime] = None,
        created_to: Optional[datetime] = None,
    ) -> Tuple[list[RazorpayTransactionItem], int]:
        normalized_type = payment_type.strip().upper().replace("-", "_") if payment_type else None
        if normalized_type and normalized_type not in {"SUBSCRIPTION", "WALLET_TOPUP"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="payment_type must be SUBSCRIPTION or WALLET_TOPUP.",
            )
        created_from = RazorpayTransactionService._as_utc(created_from)
        created_to = RazorpayTransactionService._as_utc(created_to)
        if created_from and created_to and created_from > created_to:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="created_from must be earlier than or equal to created_to.",
            )

        base = (
            db.query(WalletTopupOrder)
            .join(User, User.id == WalletTopupOrder.user_id)
            .outerjoin(
                MerchantProfile,
                MerchantProfile.id == WalletTopupOrder.merchant_profile_id,
            )
        )
        payment_type_expr = RazorpayTransactionService._payment_type_expression()

        if normalized_type:
            base = base.filter(payment_type_expr == normalized_type)
        if transaction_status:
            base = base.filter(WalletTopupOrder.status == transaction_status)
        if created_from:
            base = base.filter(WalletTopupOrder.created_at >= created_from)
        if created_to:
            base = base.filter(WalletTopupOrder.created_at <= created_to)
        if search and search.strip():
            term = f"%{search.strip()}%"
            base = base.filter(
                or_(
                    User.name.ilike(term),
                    User.email.ilike(term),
                    User.phone.ilike(term),
                    MerchantProfile.business_name.ilike(term),
                    WalletTopupOrder.receipt.ilike(term),
                    WalletTopupOrder.razorpay_order_id.ilike(term),
                    WalletTopupOrder.razorpay_payment_id.ilike(term),
                )
            )

        total = base.with_entities(func.count(func.distinct(WalletTopupOrder.id))).scalar() or 0
        rows = (
            base.options(
                joinedload(WalletTopupOrder.user),
                joinedload(WalletTopupOrder.merchant_profile),
            )
            .order_by(WalletTopupOrder.created_at.desc(), WalletTopupOrder.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        items = []
        for row in rows:
            user = row.user
            merchant = row.merchant_profile
            reason = row.failure_reason
            is_subscription = bool(
                (reason and reason.upper().startswith("SUBSCRIPTION"))
                or (row.receipt and row.receipt.upper().startswith("SUB-"))
            )
            items.append(
                RazorpayTransactionItem(
                    id=row.id,
                    payment_type="SUBSCRIPTION" if is_subscription else "WALLET_TOPUP",
                    status=row.status,
                    amount=row.amount,
                    currency=row.currency,
                    receipt=row.receipt,
                    razorpay_order_id=row.razorpay_order_id,
                    razorpay_payment_id=row.razorpay_payment_id,
                    user_id=user.id,
                    user_name=user.name,
                    user_email=user.email,
                    user_phone=user.phone,
                    merchant_profile_id=row.merchant_profile_id,
                    merchant_business_name=merchant.business_name if merchant else None,
                    failure_reason=reason,
                    created_at=row.created_at,
                    paid_at=row.paid_at,
                )
            )
        return items, total
