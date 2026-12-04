from datetime import datetime
from typing import Optional, Union
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import require_admin, require_any_authenticated, require_super_admin
from app.db.database import get_db
from app.db.models.user import User, UserRole
from app.db.models.merchant import MerchantProfile
from app.db.models.wallet import WalletTopupStatus
from app.services.auth_service import AuthService
from app.schemas.admin import (
    AdminDashboardStats,
    AdminUserCreateRequest,
    AdminUserDetailResponse,
    AdminUserListResponse,
    AdminUserRoleUpdateRequest,
    AdminUserStatusUpdateRequest,
    AdminUserUpdateRequest,
)
from app.schemas.activity_log import ActivityLogListResponse, ActivityLogResponse
from app.schemas.auth import GenericMessageResponse, TokenResponse
from app.schemas.merchant import (
    MerchantProfileResponse,
    MerchantRejectRequest,
    MerchantStatsResponse,
    MerchantUpdateRequest,
)
from app.schemas.response import (
    StandardListResponse,
    StandardResponse,
    list_response,
    success_response,
)
from app.schemas.wallet import AdminWalletTransactionResponse
from app.schemas.wallet_payment import RazorpayTransactionItem
from app.services.activity_log_service import ActivityLogService
from app.services.admin_service import AdminService
from app.services.auth_service import AuthService
from app.services.merchant_service import MerchantService
from app.services.razorpay_transaction_service import RazorpayTransactionService
from app.services.wallet_service import WalletService

router = APIRouter(prefix="/admin", tags=["Admin Operations"])


@router.get(
    "/razorpay/transactions",
    response_model=StandardListResponse[RazorpayTransactionItem],
    summary="List Razorpay payments",
    description=(
        "Paginated list of Razorpay wallet top-ups and subscription checkouts recorded "
        "by the platform. Admin access required."
    ),
)
def list_razorpay_transactions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    payment_type: Optional[str] = Query(
        None,
        description="Filter by SUBSCRIPTION or WALLET_TOPUP.",
    ),
    transaction_status: Optional[WalletTopupStatus] = Query(None, alias="status"),
    search: Optional[str] = Query(
        None,
        max_length=255,
        description="Search user, merchant, receipt, Razorpay order ID, or payment ID.",
    ),
    created_from: Optional[datetime] = Query(None),
    created_to: Optional[datetime] = Query(None),
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    items, total = RazorpayTransactionService.list_transactions(
        db=db,
        page=page,
        page_size=page_size,
        payment_type=payment_type,
        transaction_status=transaction_status,
        search=search,
        created_from=created_from,
        created_to=created_to,
    )
    return list_response(
        data=items,
        total_items=total,
        page=page,
        page_size=page_size,
        message="Razorpay transactions retrieved successfully",
    )


@router.get(
    "/transactions",
    response_model=StandardListResponse[AdminWalletTransactionResponse],
    summary="List all wallet transactions",
    description=(
        "Paginated list of every wallet transaction (transfers, QR cashback, top-ups, "
        "withdrawals, admin credits/debits) with ledger line details. "
        "Optional filter: transaction_type (e.g. P2P_TRANSFER, CASHBACK_REDEMPTION)."
    ),
)
def list_all_wallet_transactions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    transaction_type: Optional[str] = Query(
        None,
        description="Filter by type: P2P_TRANSFER, CASHBACK_REDEMPTION, ADMIN_CREDIT, WALLET_TOPUP, etc.",
    ),
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    items, total = WalletService.admin_list_transactions(
        db=db,
        page=page,
        page_size=page_size,
        transaction_type=transaction_type,
    )
    return list_response(
        data=items,
        total_items=total,
        page=page,
        page_size=page_size,
        message="Wallet transactions retrieved successfully",
    )


@router.post(
    "/members/{user_id}/impersonate",
    response_model=TokenResponse,
    summary="Open a customer profile session (Super Admin only)",
    description=(
        "Super Admin only. Returns a login token for an active customer or member. "
        "The id can be the user id, user code, or login id. "
        "Call POST /api/v1/auth/switch-back with that token to return to the admin account."
    ),
)
def impersonate_member(
    user_id: str,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TokenResponse:
    return AuthService.impersonate_user(db, current_admin, user_id)


@router.post(
    "/merchants/{merchant_id}/impersonate",
    response_model=TokenResponse,
    summary="Open a merchant session",
    description="Admin only. The id is the merchant profile id, or the merchant user id, user code, or login id.",
)
def impersonate_merchant(
    merchant_id: str,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TokenResponse:
    return AuthService.impersonate_user(db, current_admin, merchant_id, merchant_only=True)


# --- Admin Dashboard ---
@router.get(
    "/dashboard/stats",
    response_model=AdminDashboardStats,
    summary="Get admin dashboard statistics",
    description="Returns high-level platform statistics including user counts, logo counts, views, favorites, pending items, and category distribution.",
)
def get_dashboard_stats(
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminDashboardStats:
    return AdminService.get_dashboard_stats(db=db)


# --- User Management ---
@router.get(
    "/users",
    response_model=AdminUserListResponse,
    summary="List all users with filters",
    description="Search, filter by role or status, and paginate all registered users in the platform. Accessible to Super Admin, Admin, and Users.",
)
def list_users(
    role: Optional[str] = Query(None, description="Filter by role: SUPER_ADMIN, ADMIN, FIELD_STAFF"),
    is_active: Optional[bool] = Query(None, description="Filter by active status"),
    search: Optional[str] = Query(None, description="Search by name, email, or phone"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    sort: str = Query("desc", description="Sort order by user ID: 'asc' or 'desc' (latest first)"),
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> AdminUserListResponse:
    return AdminService.list_users(
        db=db,
        role=role,
        is_active=is_active,
        search=search,
        skip=skip,
        limit=limit,
        sort=sort,
    )


@router.post(
    "/users",
    response_model=AdminUserDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user with modules, region, and access controls",
    description="Allows administrator to create a user account specifying role, district, regions, city, module_access list, send_email binary flag, status, and created_by.",
)
def create_user(
    data: AdminUserCreateRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserDetailResponse:
    user = AdminService.create_user(db=db, user_data=data, current_admin=current_admin)
    return AdminService.get_user_details(db=db, user_id=user.id)


def _parse_user_id(db: Session, uid: Union[str, int]) -> int:
    val = str(uid).strip()
    if val.isdigit():
        return int(val)
    user = db.query(User).filter(User.user_code.ilike(val)).first()
    if user:
        return user.id
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"User with ID or code '{uid}' not found.",
    )


@router.get(
    "/users/{user_id}",
    response_model=AdminUserDetailResponse,
    summary="Get user details",
    description="Returns detailed profile, merchant details, submission count, and favorites count for a specific user by ID or code (e.g. 1 or ADM_1). Accessible to Super Admin, Admin, and Users.",
)
def get_user_details(
    user_id: str,
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> AdminUserDetailResponse:
    numeric_id = _parse_user_id(db, user_id)
    return AdminService.get_user_details(db=db, user_id=numeric_id)


@router.patch(
    "/users/{user_id}/role",
    response_model=AdminUserDetailResponse,
    summary="Update user role",
    description="Modifies a user's role (SUPER_ADMIN, ADMIN, FIELD_STAFF). Admins cannot demote their own account.",
)
def update_user_role(
    user_id: str,
    data: AdminUserRoleUpdateRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserDetailResponse:
    numeric_id = _parse_user_id(db, user_id)
    return AdminService.update_user_role(
        db=db,
        user_id=numeric_id,
        new_role=data.role,
        current_admin=current_admin,
    )


@router.put(
    "/users/{user_id}",
    response_model=AdminUserDetailResponse,
    summary="Update user details, active/inactive, or suspended status",
    description="Updates user profile, role, status, is_active, and is_suspended flag.",
)
@router.patch(
    "/users/{user_id}",
    response_model=AdminUserDetailResponse,
    summary="Partially update user details, active/inactive, or suspended status",
)
def update_user(
    user_id: str,
    data: AdminUserUpdateRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserDetailResponse:
    numeric_id = _parse_user_id(db, user_id)
    return AdminService.update_user(
        db=db,
        user_id=numeric_id,
        data=data,
        current_admin=current_admin,
    )


@router.put(
    "/users/{user_id}/status",
    response_model=AdminUserDetailResponse,
    summary="Activate or suspend user via PUT",
)
@router.patch(
    "/users/{user_id}/status",
    response_model=AdminUserDetailResponse,
    summary="Activate or ban user",
    description="Sets the active state of a user. Inactive users cannot log in. Admins cannot ban their own account.",
)
def update_user_status(
    user_id: str,
    data: AdminUserStatusUpdateRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserDetailResponse:
    numeric_id = _parse_user_id(db, user_id)
    return AdminService.update_user_status(
        db=db,
        user_id=numeric_id,
        is_active=data.is_active,
        current_admin=current_admin,
        status_text=data.status,
        is_suspended=data.is_suspended,
    )


@router.delete(
    "/users/{user_id}",
    response_model=GenericMessageResponse,
    summary="Delete user account",
    description="Permanently deletes a user account and cascading data. Admins cannot delete their own account.",
)
def delete_user(
    user_id: str,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> GenericMessageResponse:
    numeric_id = _parse_user_id(db, user_id)
    AdminService.delete_user(db=db, user_id=numeric_id, current_admin=current_admin)
    return GenericMessageResponse(message=f"User {user_id} successfully deleted.")


# --- Merchant Moderation & Statistics ---

@router.get(
    "/merchants/stats",
    response_model=StandardResponse[MerchantStatsResponse],
    summary="Get active/inactive merchant statistics",
    description="Returns comprehensive counts of active, inactive, pending, approved, rejected, and verified merchants with top locations and categories.",
)
def get_merchant_statistics(
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantStatsResponse]:
    stats = MerchantService.get_merchant_stats(db=db)
    return success_response(
        data=MerchantStatsResponse(**stats),
        message="Merchant statistics retrieved successfully",
    )


@router.get(
    "/merchants/stats",
    response_model=StandardResponse[MerchantStatsResponse],
    summary="Get merchant statistics (active, inactive, pending, etc.)",
    description="Aggregates active, inactive, pending, approved, and rejected merchant counts for administrator overview.",
)
def get_admin_merchant_stats(
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantStatsResponse]:
    stats = MerchantService.get_merchant_stats(db=db)
    return success_response(
        data=MerchantStatsResponse(**stats),
        message="Merchant statistics retrieved successfully.",
    )


@router.get(
    "/merchants/registration-requests",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="List merchant registration approval requests",
)
@router.get(
    "/merchants/pending",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="List pending merchants for review",
    description="Returns all merchant accounts with PENDING approval status awaiting review. Scoped to current user if Field Staff.",
)
def list_pending_merchants(
    status: Optional[str] = Query(None, description="pending, approved, rejected, or all"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    user_code: Optional[str] = Query(None, description="Filter by creator user code (e.g. FLS_1)"),
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> StandardListResponse[MerchantProfileResponse]:
    target_status = "PENDING"
    if status and status.upper() in ("APPROVED", "REJECTED", "PENDING"):
        target_status = status.upper()
    elif status and status.lower() == "all":
        target_status = None

    results, total = MerchantService.search_merchants(
        db=db,
        approval_status=target_status,
        skip=skip,
        limit=limit,
        public_only=False,
        current_user=current_user,
        user_code=user_code,
    )
    page = (skip // limit) + 1 if limit else 1
    return list_response(
        data=MerchantService.build_merchant_list_responses(
            db, results, merge_users=True, include_creator=True, include_grants=True
        ),
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Retrieved {len(results)} registration request(s)",
    )


@router.get(
    "/merchants",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="List all merchants (admin & staff view)",
    description="Endpoint to list merchants with filtering by approval status, active state, location, and keywords. Scoped to current user if Field Staff.",
)
def list_all_merchants_admin(
    approval_status: Optional[str] = Query(None, description="PENDING, APPROVED, or REJECTED"),
    is_active: Optional[bool] = Query(None, description="Filter by active status"),
    is_verified: Optional[bool] = Query(None, description="Filter by verified status"),
    location: Optional[str] = Query(None, description="Filter by location"),
    user_code: Optional[str] = Query(None, description="Filter by creator user code (e.g. FLS_1)"),
    search: Optional[str] = Query(None, description="Keyword search"),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> StandardListResponse[MerchantProfileResponse]:
    results, total = MerchantService.search_merchants(
        db=db,
        query=search,
        location=location,
        approval_status=approval_status,
        is_active=is_active,
        is_verified=is_verified,
        skip=skip,
        limit=limit,
        public_only=False,
        current_user=current_user,
        user_code=user_code,
    )
    page = (skip // limit) + 1
    return list_response(
        data=MerchantService.build_merchant_list_responses(
            db, results, merge_users=True, include_creator=True, include_grants=True
        ),
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Retrieved {len(results)} merchant(s)",
    )


@router.post(
    "/merchants/{merchant_id}/approve",
    response_model=StandardResponse[MerchantProfileResponse],
    summary="Approve a merchant application",
    description="Approves a merchant profile, sets approval_status=APPROVED, is_verified=True, and sends an in-app notification to the merchant.",
)
def approve_merchant(
    merchant_id: int,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantProfileResponse]:
    approved = MerchantService.approve_merchant(
        db=db, merchant_id=merchant_id, admin_user=current_admin
    )
    return success_response(
        data=MerchantService.build_merchant_response(approved, include_grants=True),
        message=f"Merchant '{approved.business_name}' approved successfully",
    )


@router.post(
    "/merchants/{merchant_id}/reject",
    response_model=StandardResponse[MerchantProfileResponse],
    summary="Reject a merchant application",
    description="Rejects a merchant profile with a mandatory reason and sends an in-app notification to the merchant.",
)
def reject_merchant(
    merchant_id: int,
    data: MerchantRejectRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantProfileResponse]:
    rejected = MerchantService.reject_merchant(
        db=db,
        merchant_id=merchant_id,
        reason=data.rejection_reason,
        admin_user=current_admin,
    )
    return success_response(
        data=MerchantService.build_merchant_response(rejected),
        message=f"Merchant '{rejected.business_name}' rejected",
    )


@router.put(
    "/merchants/{merchant_id}",
    response_model=MerchantProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update merchant profile by ID",
    description="Updates business details, location, contact, social, media, or services for a specific merchant.",
)
@router.patch(
    "/merchants/{merchant_id}",
    response_model=MerchantProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Partially update merchant profile by ID",
)
def admin_update_merchant(
    merchant_id: int,
    data: MerchantUpdateRequest,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    merchant = MerchantService.get_merchant_by_id(db=db, merchant_id=merchant_id)
    updated = MerchantService.update_merchant(db=db, merchant=merchant, data=data)
    return MerchantService.build_merchant_response(updated)


@router.delete(
    "/merchants/{merchant_id}",
    response_model=GenericMessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete merchant profile by ID",
    description="Permanently deletes a merchant profile from the database.",
)
def admin_delete_merchant(
    merchant_id: int,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> GenericMessageResponse:
    MerchantService.delete_merchant(db=db, merchant_id=merchant_id)
    return GenericMessageResponse(message=f"Merchant {merchant_id} deleted successfully.")


# --- Activity Audit Logs ---

@router.get(
    "/activity-logs",
    response_model=StandardListResponse[ActivityLogResponse],
    summary="List activity audit logs",
    description="Audit logs for system and admin actions (approvals, rejections, user updates, registrations).",
)
def list_activity_logs(
    action: Optional[str] = Query(None, description="Filter by action name (e.g. MERCHANT_APPROVED)"),
    entity_type: Optional[str] = Query(None, description="Filter by entity type (e.g. MERCHANT, USER)"),
    user_id: Optional[int] = Query(None, description="Filter by performing user ID"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardListResponse[ActivityLogResponse]:
    items, total = ActivityLogService.list_activity_logs(
        db=db,
        action=action,
        entity_type=entity_type,
        user_id=user_id,
        skip=skip,
        limit=limit,
    )
    page = (skip // limit) + 1
    return list_response(
        data=[ActivityLogResponse(**item) for item in items],
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Retrieved {len(items)} activity log(s)",
    )


@router.get(
    "/activity-logs/actions",
    response_model=StandardResponse[list],
    summary="Get distinct activity log action types",
    description="Returns a list of all distinct action types present in the activity logs for filter dropdowns.",
)
def get_activity_log_actions(
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[list]:
    actions = ActivityLogService.get_action_types(db=db)
    return success_response(
        data=actions,
        message="Action types retrieved successfully",
    )


# ── Impersonation Endpoints ──

@router.post(
    "/members/{user_id}/impersonate",
    response_model=TokenResponse,
    summary="Impersonate customer or merchant by user id, user_code, or login_id (Super Admin only)",
)
def impersonate_member(
    user_id: str,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TokenResponse:
    target_user = None
    if user_id.isdigit():
        target_user = db.query(User).filter(User.id == int(user_id)).first()
    if not target_user:
        target_user = db.query(User).filter(
            (User.user_code == user_id) | (User.login_id == user_id)
        ).first()

    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member '{user_id}' not found.",
        )

    if not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account is inactive.",
        )

    role_val = UserRole.coerce(target_user.role).value
    if role_val in ("SUPER_ADMIN", "ADMIN"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot impersonate an admin account.",
        )

    return AuthService.generate_token_pair(target_user, impersonated_by=admin_user.id)


@router.post(
    "/merchants/{merchant_id}/impersonate",
    response_model=TokenResponse,
    summary="Impersonate merchant from merchant table ID or user ID/code",
)
def impersonate_merchant(
    merchant_id: str,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TokenResponse:
    profile = None
    if merchant_id.isdigit():
        profile = db.query(MerchantProfile).filter(MerchantProfile.id == int(merchant_id)).first()
        if not profile:
            profile = db.query(MerchantProfile).filter(MerchantProfile.user_id == int(merchant_id)).first()
    if not profile:
        profile = db.query(MerchantProfile).filter(MerchantProfile.user_code == merchant_id).first()

    target_user = None
    if profile and profile.user_id:
        target_user = db.query(User).filter(User.id == profile.user_id).first()

    if not target_user and merchant_id.isdigit():
        target_user = db.query(User).filter(User.id == int(merchant_id)).first()
    if not target_user:
        target_user = db.query(User).filter(
            (User.user_code == merchant_id) | (User.login_id == merchant_id)
        ).first()

    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Merchant '{merchant_id}' not found.",
        )

    if not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Merchant account is inactive.",
        )

    role_val = UserRole.coerce(target_user.role).value
    if role_val in ("SUPER_ADMIN", "ADMIN"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot impersonate an admin account.",
        )

    return AuthService.generate_token_pair(target_user, impersonated_by=admin_user.id)
