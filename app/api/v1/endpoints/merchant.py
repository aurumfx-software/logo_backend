import os
import shutil
import uuid
from typing import List, Optional
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_current_user_optional,
    optional_security_scheme,
    require_admin,
    require_role,
    require_any_authenticated,
)
from app.core.config import settings
from app.db.database import get_db
from app.db.models.merchant import MerchantProfile
from app.db.models.user import User, UserRole
from app.schemas.advertisement import (
    AdvertisementCreateRequest,
    AdvertisementResponse,
    AdvertisementUpdateRequest,
)
from app.schemas.auth import GenericMessageResponse, LogoutRequest, LogoutResponse, SafeUserResponse, TokenResponse
from app.schemas.merchant import (
    LocationCountItem,
    MerchantDiscoveryMetaResponse,
    MerchantLoginOTPRequest,
    MerchantLoginOTPResponse,
    MerchantLoginRequest,
    MerchantMediaUploadResponse,
    MerchantOnboardingRequest,
    MerchantOnboardingResponse,
    MerchantPhotosUploadResponse,
    MerchantProfileResponse,
    MerchantRegisterRequest,
    MerchantRegisterResponse,
    MerchantRegistrationOrderRequest,
    MerchantRegistrationOrderResponse,
    MerchantRejectRequest,
    MerchantStatsResponse,
    MerchantUpdateRequest,
    MerchantVerifyOTPLoginRequest,
    ServiceCountItem,
)
from app.schemas.response import (
    StandardListResponse,
    StandardResponse,
    list_response,
    success_response,
)
from app.services.admin_service import AdminService
from app.services.advertisement_service import AdvertisementService
from app.services.merchant_service import MerchantService
from app.services.auth_service import AuthService

router = APIRouter(prefix="/merchants", tags=["Merchants"])

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".avi", ".mkv", ".3gp"}
ALLOWED_DOCUMENT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx"}


def _assert_merchant_media_permissions(
    db: Session,
    merchant: Optional[MerchantProfile],
    current_user: Optional[User],
    *,
    data: Optional[MerchantUpdateRequest] = None,
    uploading_photos: bool = False,
    uploading_videos: bool = False,
) -> None:
    """Enforce Admin-ticked subscription permissions on merchant profile photo/video updates."""
    if current_user is None:
        return
    role_val = str(getattr(current_user.role, "value", current_user.role) or "").strip().upper()
    if role_val in ("ADMIN", "SUPER_ADMIN", "FIELD_STAFF", "MANAGER"):
        return

    from app.services.subscription_service import SubscriptionService

    grants = SubscriptionService.get_merchant_grants(
        db,
        merchant.id if merchant else None,
        user_id=current_user.id,
        include_user_seller=False,
    )

    if uploading_photos and not grants.get("merchant_profile_photos"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active subscription with 'Store Profile Photos' permission is required to upload shop photos.",
        )
    if uploading_videos and not grants.get("merchant_profile_video"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active subscription with 'Store Tour & Promo Video' permission is required to upload a store video.",
        )
    if data is None or merchant is None:
        return

    existing_photos = {
        str(p).strip()
        for p in (
            [
                merchant.photo_1,
                merchant.photo_2,
                merchant.photo_3,
                merchant.photo_4,
                merchant.photo_5,
                merchant.photo_6,
            ]
            + list(merchant.merchant_photos or [])
        )
        if p and str(p).strip()
    }
    incoming_photos = []
    for attr in ("photo_1", "photo_2", "photo_3", "photo_4", "photo_5", "photo_6"):
        val = getattr(data, attr, None)
        if val and str(val).strip():
            incoming_photos.append(str(val).strip())
    for attr in ("photos", "merchant_photos"):
        lst = getattr(data, attr, None)
        if isinstance(lst, list):
            for val in lst:
                if val and str(val).strip():
                    incoming_photos.append(str(val).strip())

    if any(p not in existing_photos for p in incoming_photos) and not grants.get("merchant_profile_photos"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active subscription with 'Store Profile Photos' permission is required to add or update store photos.",
        )

    existing_videos = {
        str(v).strip()
        for v in ([merchant.video_url] + list(merchant.merchant_videos or []))
        if v and str(v).strip()
    }
    incoming_videos = []
    if getattr(data, "video_url", None) and str(data.video_url).strip():
        incoming_videos.append(str(data.video_url).strip())
    if isinstance(getattr(data, "merchant_videos", None), list):
        for v in data.merchant_videos:
            if v and str(v).strip():
                incoming_videos.append(str(v).strip())

    if any(v not in existing_videos for v in incoming_videos) and not grants.get("merchant_profile_video"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active subscription with 'Store Tour & Promo Video' permission is required to add or update store video.",
        )


@router.post(
    "/register/razorpay-order",
    response_model=MerchantRegistrationOrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create Razorpay order for new merchant registration subscription plan",
)
def create_merchant_registration_razorpay_order(
    payload: Optional[MerchantRegistrationOrderRequest] = None,
    db: Session = Depends(get_db),
) -> MerchantRegistrationOrderResponse:
    from app.services.subscription_service import SubscriptionService

    res = SubscriptionService.create_merchant_registration_order(
        db=db,
        email=payload.email if payload else None,
        business_name=payload.business_name if payload else None,
        package_id=payload.package_id if payload else None,
        package_code=payload.package_code if payload else None,
    )
    return MerchantRegistrationOrderResponse(**res)


@router.post(
    "/register",
    response_model=MerchantRegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new merchant",
    description=(
        "Creates a merchant owner in users (role MERCHANT) and a pending business profile in merchant_profiles. "
        "Requires selecting an active Merchant Subscription Plan and completing Razorpay payment."
    ),
)
def register_merchant(
    merchant_data: MerchantRegisterRequest,
    db: Session = Depends(get_db),
) -> MerchantRegisterResponse:
    from app.services.subscription_service import SubscriptionService

    if merchant_data.accepts_cash_in_hand and not merchant_data.razorpay_payment_id:
        order_id = f"CASH_IN_HAND_{merchant_data.package_id or merchant_data.package_code or 'REG'}"
        payment_id = order_id
    else:
        order_id, payment_id = SubscriptionService.assert_merchant_registration_payment(
            merchant_data.razorpay_order_id,
            merchant_data.razorpay_payment_id,
            merchant_data.razorpay_signature,
            db=db,
            package_id=merchant_data.package_id,
            package_code=merchant_data.package_code,
        )
    user, merchant = MerchantService.register_merchant(db=db, data=merchant_data)
    SubscriptionService.record_merchant_registration_subscription(
        db=db,
        user=user,
        merchant=merchant,
        payment_reference=payment_id or order_id,
        package_id=merchant_data.package_id,
        package_code=merchant_data.package_code,
    )
    from app.services.wallet_service import WalletService

    WalletService.prepare_new_merchant_wallet(db, user)
    db.refresh(merchant)
    grants = SubscriptionService.get_merchant_grants(db, merchant.id, user_id=user.id)
    return MerchantRegisterResponse(
        message="Merchant registered successfully",
        user=SafeUserResponse.model_validate(user),
        merchant=MerchantService.build_merchant_response(merchant, merchant_grants=grants),
    )


@router.post(
    "",
    response_model=MerchantOnboardingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create or onboard a merchant",
    description="Registers/creates a new merchant profile with full business, location, rating, contact, social, and media details.",
)
@router.post(
    "/create",
    response_model=MerchantOnboardingResponse,
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
)
@router.post(
    "/onboard",
    response_model=MerchantOnboardingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Field Staff Merchant Onboarding",
    description=(
        "Registers a new merchant via the Field Staff Onboarding Form or Self-Registration (Subscription plan payment required for self-registration)."
    ),
)
@router.post(
    "/onboarding",
    response_model=MerchantOnboardingResponse,
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
)
def onboard_merchant(
    data: MerchantOnboardingRequest,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> MerchantOnboardingResponse:
    from app.services.subscription_service import SubscriptionService

    role_val = (
        str(getattr(current_user.role, "value", current_user.role) or "").strip().upper()
        if current_user
        else ""
    )
    is_privileged = role_val in ("ADMIN", "SUPER_ADMIN", "FIELD_STAFF", "MANAGER")
    payment_ref = None
    if not is_privileged:
        if getattr(data, "accepts_cash_in_hand", False) and not data.razorpay_payment_id:
            payment_ref = f"CASH_IN_HAND_{data.package_id or data.package_code or 'REG'}"
        else:
            order_id, payment_id = SubscriptionService.assert_merchant_registration_payment(
                data.razorpay_order_id,
                data.razorpay_payment_id,
                data.razorpay_signature,
                db=db,
                package_id=data.package_id,
                package_code=data.package_code,
            )
            payment_ref = payment_id or order_id

    user, merchant = MerchantService.onboard_merchant(
        db=db, data=data, onboarded_by=current_user
    )
    if payment_ref or data.package_id or data.package_code:
        SubscriptionService.record_merchant_registration_subscription(
            db=db,
            user=user,
            merchant=merchant,
            payment_reference=payment_ref or f"PKG_{data.package_id or data.package_code}",
            package_id=data.package_id,
            package_code=data.package_code,
        )
        db.refresh(merchant)
    from app.services.wallet_service import WalletService

    WalletService.prepare_new_merchant_wallet(db, user)
    grants = SubscriptionService.get_merchant_grants(db, merchant.id, user_id=user.id)
    return MerchantOnboardingResponse(
        message="Merchant onboarded successfully",
        merchant=MerchantService.build_merchant_response(merchant, merchant_grants=grants),
        user=SafeUserResponse.model_validate(user),
    )


@router.post(
    "/upload-media",
    response_model=MerchantMediaUploadResponse,
    summary="Upload merchant photos, videos, and verification documents",
    description=(
        "Uploads shop front photos, promotional videos, and verification documents. "
        "Optionally associates the media directly with a merchant if merchant_id is provided."
    ),
)
def upload_merchant_media(
    photos: Optional[List[UploadFile]] = File(None, description="Shop front or gallery photos (JPG, PNG, WEBP)"),
    videos: Optional[List[UploadFile]] = File(None, description="Shop videos (MP4, MOV, WEBM, AVI)"),
    documents: Optional[List[UploadFile]] = File(None, description="Verification documents (PDF, JPG, PNG)"),
    files: Optional[List[UploadFile]] = File(None, description="General media files auto-detected by extension"),
    merchant_id: Optional[int] = Form(None, description="Optional merchant ID to attach media to"),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> MerchantMediaUploadResponse:
    if current_user is not None:
        has_img = bool(photos) or any(
            os.path.splitext(getattr(f, "filename", "") or "")[1].lower() in ALLOWED_IMAGE_EXTENSIONS
            for f in (files or [])
        )
        has_vid = bool(videos) or any(
            os.path.splitext(getattr(f, "filename", "") or "")[1].lower() in ALLOWED_VIDEO_EXTENSIONS
            for f in (files or [])
        )
        if has_img or has_vid:
            target_shop = (
                db.query(MerchantProfile).filter(MerchantProfile.id == merchant_id).first()
                if merchant_id
                else None
            )
            _assert_merchant_media_permissions(
                db,
                target_shop,
                current_user,
                uploading_photos=has_img,
                uploading_videos=has_vid,
            )

    photos_dir = os.path.join("uploads", "merchants", "photos")
    videos_dir = os.path.join("uploads", "merchants", "videos")
    documents_dir = os.path.join("uploads", "merchants", "documents")

    os.makedirs(photos_dir, exist_ok=True)
    os.makedirs(videos_dir, exist_ok=True)
    os.makedirs(documents_dir, exist_ok=True)

    saved_photos: List[str] = []
    saved_videos: List[str] = []
    saved_docs: List[str] = []

    def _save_file(file: UploadFile, target_dir: str, prefix_url: str) -> str:
        ext = os.path.splitext(file.filename)[1].lower() if file.filename else ""
        unique_name = f"{uuid.uuid4().hex}{ext}"
        dest_path = os.path.join(target_dir, unique_name)
        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        return f"{prefix_url}/{unique_name}"

    if photos:
        for p in photos:
            if not p or not p.filename:
                continue
            ext = os.path.splitext(p.filename)[1].lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Photo {p.filename} has unsupported format. Allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS))}",
                )
            saved_photos.append(_save_file(p, photos_dir, "/static/merchants/photos"))

    if videos:
        for v in videos:
            if not v or not v.filename:
                continue
            ext = os.path.splitext(v.filename)[1].lower()
            if ext not in ALLOWED_VIDEO_EXTENSIONS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Video {v.filename} has unsupported format. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTENSIONS))}",
                )
            from app.services.storage_service import storage_service
            saved_url = storage_service.upload_file(v, folder="merchants/videos")
            if saved_url.startswith("http://") and "/static/" in saved_url:
                saved_url = saved_url[saved_url.index("/static/"):]
            saved_videos.append(saved_url)

    if documents:
        for d in documents:
            if not d or not d.filename:
                continue
            ext = os.path.splitext(d.filename)[1].lower()
            if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Document {d.filename} has unsupported format. Allowed: {', '.join(sorted(ALLOWED_DOCUMENT_EXTENSIONS))}",
                )
            saved_docs.append(_save_file(d, documents_dir, "/static/merchants/documents"))

    if files:
        for f in files:
            if not f or not f.filename:
                continue
            ext = os.path.splitext(f.filename)[1].lower()
            if ext in ALLOWED_IMAGE_EXTENSIONS:
                saved_photos.append(_save_file(f, photos_dir, "/static/merchants/photos"))
            elif ext in ALLOWED_VIDEO_EXTENSIONS:
                from app.services.storage_service import storage_service
                saved_url = storage_service.upload_file(f, folder="merchants/videos")
                if saved_url.startswith("http://") and "/static/" in saved_url:
                    saved_url = saved_url[saved_url.index("/static/"):]
                saved_videos.append(saved_url)
            elif ext in ALLOWED_DOCUMENT_EXTENSIONS:
                saved_docs.append(_save_file(f, documents_dir, "/static/merchants/documents"))
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"File {f.filename} has unsupported extension: {ext}",
                )

    all_urls = saved_photos + saved_videos + saved_docs

    if merchant_id:
        MerchantService.attach_media(
            db=db,
            merchant_id=merchant_id,
            photos=saved_photos,
            videos=saved_videos,
            documents=saved_docs,
        )

    return MerchantMediaUploadResponse(
        message=f"Successfully uploaded {len(all_urls)} file(s).",
        photos=saved_photos,
        videos=saved_videos,
        documents=saved_docs,
        all_urls=all_urls,
        total_files=len(all_urls),
    )


@router.post(
    "/{merchant_id}/upload-media",
    response_model=MerchantMediaUploadResponse,
    summary="Upload media and attach directly to merchant ID",
    description="Uploads photos, videos, and documents directly linked to a specific merchant ID.",
)
def upload_merchant_media_by_id(
    merchant_id: int,
    photos: Optional[List[UploadFile]] = File(None, description="Shop front or gallery photos"),
    videos: Optional[List[UploadFile]] = File(None, description="Shop tour or promotion videos"),
    documents: Optional[List[UploadFile]] = File(None, description="Verification documents or licenses"),
    files: Optional[List[UploadFile]] = File(None, description="General media files auto-detected by extension"),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> MerchantMediaUploadResponse:
    return upload_merchant_media(
        photos=photos,
        videos=videos,
        documents=documents,
        files=files,
        merchant_id=merchant_id,
        current_user=current_user,
        db=db,
    )


@router.get(
    "/me",
    response_model=MerchantProfileResponse,
    summary="Get current merchant profile",
    description=(
        "Returns the business profile for the currently authenticated merchant. "
        "cashback_percent and company_fee_percent are the values stored on merchant_profiles."
    ),
)
def get_my_merchant_profile(
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    from app.services.subscription_service import SubscriptionService

    merchant = MerchantService.get_merchant_by_user_id(
        db=db, user_id=current_user.id
    )
    db.refresh(merchant)
    grants = SubscriptionService.get_merchant_grants(db, merchant.id, user_id=current_user.id)
    return MerchantService.build_merchant_response(merchant, merchant_grants=grants)


@router.put(
    "/me",
    response_model=MerchantProfileResponse,
    summary="Update current merchant profile",
    description="Updates business details, timing, location, address, contact, or services.",
)
def update_my_merchant_profile(
    update_data: MerchantUpdateRequest,
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    from app.services.subscription_service import SubscriptionService

    merchant = MerchantService.get_merchant_by_user_id(
        db=db, user_id=current_user.id
    )
    _assert_merchant_media_permissions(db, merchant, current_user, data=update_data)
    updated = MerchantService.update_merchant(
        db=db, merchant=merchant, data=update_data
    )
    grants = SubscriptionService.get_merchant_grants(db, updated.id, user_id=current_user.id)
    return MerchantService.build_merchant_response(updated, merchant_grants=grants)


@router.get(
    "/my-merchants",
    response_model=List[MerchantProfileResponse],
    summary="Get all merchants created by / assigned to current user",
    description="Returns the merchants scoped to the authenticated user's user_id.",
)
@router.get(
    "/my",
    response_model=List[MerchantProfileResponse],
    include_in_schema=False,
)
def get_my_merchants(
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> List[MerchantProfileResponse]:
    from app.services.subscription_service import SubscriptionService

    merchants = MerchantService.list_merchants(
        db=db,
        current_user=current_user,
        limit=200,
        scope_to_current_user=True,
    )
    return [
        MerchantService.build_merchant_response(
            m,
            merchant_grants=SubscriptionService.get_merchant_grants(
                db, m.id, user_id=current_user.id
            ),
        )
        for m in merchants
    ]


@router.post(
    "/{merchant_id}/approve",
    response_model=StandardResponse[MerchantProfileResponse],
    summary="Approve a merchant profile",
    description="Approves a merchant profile, sets approval_status=APPROVED, is_verified=True, and notifies the merchant.",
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
    "/{merchant_id}/reject",
    response_model=StandardResponse[MerchantProfileResponse],
    summary="Reject a merchant profile",
    description="Rejects a merchant profile with optional reason and notifies the merchant.",
)
def reject_merchant(
    merchant_id: int,
    data: Optional[MerchantRejectRequest] = None,
    current_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantProfileResponse]:
    reason = data.rejection_reason if data else "Application rejected by administration."
    rejected = MerchantService.reject_merchant(
        db=db,
        merchant_id=merchant_id,
        reason=reason,
        admin_user=current_admin,
    )
    return success_response(
        data=MerchantService.build_merchant_response(rejected),
        message=f"Merchant '{rejected.business_name}' rejected",
    )


@router.post(
    "/upload-photos",
    response_model=MerchantPhotosUploadResponse,
    summary="Upload multiple merchant shop/service photos",
    description="Uploads one or more merchant photos (JPG, PNG, WEBP) and attaches them to the merchant profile.",
)
def upload_merchant_photos(
    photos: List[UploadFile] = File(...),
    current_user: User = Depends(require_any_authenticated),
    db: Session = Depends(get_db),
) -> MerchantPhotosUploadResponse:
    merchant = MerchantService.get_merchant_by_user_id(
        db=db, user_id=current_user.id
    )
    _assert_merchant_media_permissions(db, merchant, current_user, uploading_photos=True)

    upload_dir = os.path.join("uploads", "merchants")
    os.makedirs(upload_dir, exist_ok=True)

    saved_urls = []
    for photo in photos:
        ext = os.path.splitext(photo.filename)[1].lower() if photo.filename else ""
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File {photo.filename} has an invalid format. Allowed: JPG, JPEG, PNG, WEBP.",
            )

        unique_name = f"{uuid.uuid4().hex}{ext}"
        dest_path = os.path.join(upload_dir, unique_name)
        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(photo.file, buffer)

        saved_urls.append(f"/static/merchants/{unique_name}")

    updated_merchant = MerchantService.add_photos(
        db=db, merchant=merchant, new_photo_urls=saved_urls
    )

    return MerchantPhotosUploadResponse(
        message=f"Successfully uploaded {len(saved_urls)} photo(s).",
        uploaded_photo_urls=saved_urls,
        total_photos=updated_merchant.merchant_photos,
    )


@router.get(
    "/registration-requests",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="List merchant registration approval requests",
)
def list_merchant_registration_requests(
    status: Optional[str] = Query(None, description="pending, approved, rejected, or all"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    user_code: Optional[str] = Query(None, description="Filter by creator user code (e.g. FLS_1)"),
    current_user: Optional[User] = Depends(get_current_user_optional),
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
    "",
    response_model=List[MerchantProfileResponse],
    summary="Discover & list merchants",
    description="Public catalog of approved merchants. No login required. Optional filters: category, location, user_code, status.",
)
def list_merchants(
    category: Optional[str] = Query(None, description="Filter by category (e.g. Salon, Restaurant)"),
    location: Optional[str] = Query(None, description="Filter by location/city"),
    user_code: Optional[str] = Query(None, description="Filter by creator user code (e.g. FLS_1)"),
    status: Optional[str] = Query(None, description="Filter by status/approval status (e.g. pending, approved, all)"),
    approval_status: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=2000),
    db: Session = Depends(get_db),
) -> List[MerchantProfileResponse]:
    raw_status = (approval_status or status or "").strip()
    is_all_requested = raw_status.lower() in ("all", "any")
    target_status = None if is_all_requested else (raw_status.upper() if raw_status else None)

    try:
        if is_all_requested or (target_status and target_status != "APPROVED"):
            results, _ = MerchantService.search_merchants(
                db=db,
                category=category,
                location=location,
                approval_status=target_status,
                skip=skip,
                limit=limit,
                public_only=False,
                user_code=user_code,
            )
            merchants = results
        else:
            merchants = MerchantService.list_merchants(
                db=db,
                category=category,
                location=location,
                skip=skip,
                limit=limit,
                current_user=None,
                user_code=user_code,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Unable to load merchants: {exc}",
        ) from exc

    return MerchantService.build_merchant_list_responses(
        db=db,
        merchants=merchants,
        merge_users=True,
        include_creator=False,
    )


@router.get(
    "/search",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="Search merchants by location, service, and keywords",
    description="Unified search across location, services, categories, and business name with standardized response.",
)
def search_merchants(
    q: Optional[str] = Query(None, description="General search keyword (name, service, category, location)"),
    location: Optional[str] = Query(None, description="Search by location / city / area"),
    service: Optional[str] = Query(None, description="Search by specific service offered (e.g. Haircut, Facial)"),
    category: Optional[str] = Query(None, description="Filter by category (e.g. Salon, Spa)"),
    user_code: Optional[str] = Query(None, description="Filter by creator user code (e.g. FLS_1)"),
    is_verified: Optional[bool] = Query(None, description="Filter by verified status"),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> StandardListResponse[MerchantProfileResponse]:
    results, total = MerchantService.search_merchants(
        db=db,
        query=q,
        location=location,
        service=service,
        category=category,
        is_verified=is_verified,
        skip=skip,
        limit=limit,
        public_only=True,
        current_user=current_user,
        user_code=user_code,
    )
    AdminService.record_search(db, "merchant_search", q or location or service or category)
    page = (skip // limit) + 1
    return list_response(
        data=[MerchantService.build_merchant_response(m) for m in results],
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Found {total} merchant(s) matching search criteria",
    )


@router.get(
    "/search/location",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="Search merchants by location",
    description="Dedicated location search finding merchants by city, area, or address.",
)
def search_merchants_by_location(
    location: str = Query(..., min_length=2, description="City, area, or locality name to search"),
    category: Optional[str] = Query(None, description="Optional category filter"),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> StandardListResponse[MerchantProfileResponse]:
    results, total = MerchantService.search_merchants(
        db=db,
        location=location,
        category=category,
        skip=skip,
        limit=limit,
        public_only=True,
        current_user=current_user,
    )
    AdminService.record_search(db, "merchant_location", location)
    page = (skip // limit) + 1
    return list_response(
        data=[MerchantService.build_merchant_response(m) for m in results],
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Found {total} merchant(s) in '{location}'",
    )


@router.get(
    "/search/service",
    response_model=StandardListResponse[MerchantProfileResponse],
    summary="Search merchants by service",
    description="Dedicated service search finding merchants offering a specific service (e.g. Haircut, Spa, Car Wash).",
)
def search_merchants_by_service(
    service: str = Query(..., min_length=2, description="Service name to search (e.g. Haircut, Oil Change)"),
    location: Optional[str] = Query(None, description="Optional location filter"),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> StandardListResponse[MerchantProfileResponse]:
    results, total = MerchantService.search_merchants(
        db=db,
        service=service,
        location=location,
        skip=skip,
        limit=limit,
        public_only=True,
        current_user=current_user,
    )
    AdminService.record_search(db, "merchant_service", service)
    page = (skip // limit) + 1
    return list_response(
        data=[MerchantService.build_merchant_response(m) for m in results],
        total_items=total,
        page=page,
        page_size=limit,
        message=f"Found {total} merchant(s) offering service '{service}'",
    )


@router.get(
    "/stats",
    response_model=StandardResponse[MerchantStatsResponse],
    summary="Get active and inactive merchant statistics",
    description="Aggregates platform merchant statistics including active, inactive, pending, approved, rejected, and verified counts.",
)
def get_merchant_statistics(
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantStatsResponse]:
    stats = MerchantService.get_merchant_stats(db=db)
    return success_response(
        data=MerchantStatsResponse(**stats),
        message="Merchant statistics retrieved successfully",
    )


@router.get(
    "/locations",
    response_model=StandardResponse[List[LocationCountItem]],
    summary="Get merchant locations",
    description="Returns available merchant locations with active merchant counts and optional search filter.",
)
def get_merchant_locations(
    query: Optional[str] = Query(None, description="Filter locations by name"),
    db: Session = Depends(get_db),
) -> StandardResponse[List[LocationCountItem]]:
    locations = MerchantService.get_locations_with_counts(db=db, query=query)
    return success_response(
        data=[LocationCountItem(**loc) for loc in locations],
        message="Locations retrieved successfully",
    )


@router.get(
    "/services",
    response_model=StandardResponse[List[ServiceCountItem]],
    summary="Get merchant services",
    description="Returns available merchant services with active merchant counts and optional search filter.",
)
def get_merchant_services(
    query: Optional[str] = Query(None, description="Filter services by name"),
    db: Session = Depends(get_db),
) -> StandardResponse[List[ServiceCountItem]]:
    services = MerchantService.get_services_with_counts(db=db, query=query)
    return success_response(
        data=[ServiceCountItem(**svc) for svc in services],
        message="Services retrieved successfully",
    )


@router.get(
    "/discovery-meta",
    response_model=StandardResponse[MerchantDiscoveryMetaResponse],
    summary="Get discovery metadata (locations & services)",
    description="Returns distinct locations, services, and categories for search suggestions and dropdowns.",
)
@router.get(
    "/meta/discovery",
    response_model=StandardResponse[MerchantDiscoveryMetaResponse],
    include_in_schema=False,
)
def get_discovery_metadata(
    db: Session = Depends(get_db),
) -> StandardResponse[MerchantDiscoveryMetaResponse]:
    meta = MerchantService.get_discovery_metadata(db=db)
    return success_response(
        data=MerchantDiscoveryMetaResponse(**meta),
        message="Discovery metadata retrieved successfully",
    )



@router.get(
    "/my-merchants",
    summary="Get list of merchants owned by current user",
    description="Returns all merchant profiles associated with current authenticated user.",
)
def get_my_merchants_list(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.db.models.merchant import MerchantProfile
    merchants = (
        db.query(MerchantProfile)
        .filter(MerchantProfile.user_id == current_user.id)
        .order_by(MerchantProfile.id.desc())
        .all()
    )
    if not merchants and current_user.email:
        merchants = (
            db.query(MerchantProfile)
            .filter(MerchantProfile.email.ilike(current_user.email))
            .order_by(MerchantProfile.id.desc())
            .all()
        )
    return [MerchantService.build_merchant_response(m) for m in merchants]

@router.get(
    "/me",
    response_model=MerchantProfileResponse,
    summary="Get current merchant's profile",
    description="Returns the merchant profile of the currently authenticated merchant user.",
)
def get_current_merchant_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    from app.db.models.merchant import MerchantProfile
    merchant = (
        db.query(MerchantProfile)
        .filter(MerchantProfile.user_id == current_user.id)
        .order_by(MerchantProfile.id.desc())
        .first()
    )
    if not merchant and current_user.email:
        merchant = (
            db.query(MerchantProfile)
            .filter(MerchantProfile.email.ilike(current_user.email))
            .order_by(MerchantProfile.id.desc())
            .first()
        )
    if not merchant and current_user.phone:
        clean_p = current_user.phone.strip().replace(" ", "").replace("-", "")[-10:]
        merchant = (
            db.query(MerchantProfile)
            .filter(MerchantProfile.phone.endswith(clean_p))
            .order_by(MerchantProfile.id.desc())
            .first()
        )
    if not merchant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Merchant profile not found for current user.",
        )
    from app.services.subscription_service import SubscriptionService

    grants = SubscriptionService.get_merchant_grants(db, merchant.id, user_id=current_user.id)
    return MerchantService.build_merchant_response(
        merchant,
        advertisements=AdvertisementService.list_visible(db, merchant.id),
        merchant_grants=grants,
    )


@router.post(
    "/me/advertisements",
    response_model=StandardResponse[AdvertisementResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create a merchant advertisement",
    description="Merchant advertisement form. The active advertisement is shown on that merchant's details screen.",
)
def create_merchant_advertisement(
    data: AdvertisementCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StandardResponse[AdvertisementResponse]:
    merchant = AdvertisementService.merchant_for_user(db, current_user)
    from app.services.subscription_service import SubscriptionService

    SubscriptionService.assert_merchant_grant(
        db,
        merchant.id,
        "can_add_detail_page_ad",
        "The ₹3999 plan is required to add an advertisement on the merchant details page.",
    )
    ad = AdvertisementService.create(db, merchant, data)
    return success_response(
        data=AdvertisementResponse.model_validate(ad),
        message="Advertisement created",
    )


@router.get(
    "/me/advertisements",
    response_model=StandardListResponse[AdvertisementResponse],
    summary="List the current merchant's advertisements",
)
def list_my_advertisements(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StandardListResponse[AdvertisementResponse]:
    merchant = AdvertisementService.merchant_for_user(db, current_user)
    ads = AdvertisementService.list_for_merchant(db, merchant.id)
    return list_response(
        data=[AdvertisementResponse.model_validate(ad) for ad in ads],
        total_items=len(ads),
        page_size=max(len(ads), 1),
        message="Advertisements retrieved",
    )


@router.put(
    "/me/advertisements/{advertisement_id}",
    response_model=StandardResponse[AdvertisementResponse],
    summary="Update a merchant advertisement",
)
def update_merchant_advertisement(
    advertisement_id: int,
    data: AdvertisementUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StandardResponse[AdvertisementResponse]:
    merchant = AdvertisementService.merchant_for_user(db, current_user)
    ad = AdvertisementService.update(db, merchant.id, advertisement_id, data)
    return success_response(
        data=AdvertisementResponse.model_validate(ad),
        message="Advertisement updated",
    )


@router.delete(
    "/me/advertisements/{advertisement_id}",
    response_model=GenericMessageResponse,
    summary="Delete a merchant advertisement",
)
def delete_merchant_advertisement(
    advertisement_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GenericMessageResponse:
    merchant = AdvertisementService.merchant_for_user(db, current_user)
    AdvertisementService.delete(db, merchant.id, advertisement_id)
    return GenericMessageResponse(message="Advertisement deleted")


@router.get(
    "/{merchant_id}/advertisements",
    response_model=StandardListResponse[AdvertisementResponse],
    summary="Advertisements shown on a merchant details screen",
    description="Returns active advertisements for the merchant a customer is viewing.",
)
def list_merchant_advertisements(
    merchant_id: int,
    db: Session = Depends(get_db),
) -> StandardListResponse[AdvertisementResponse]:
    merchant = MerchantService.get_merchant_by_id(db=db, merchant_id=merchant_id)
    ads = AdvertisementService.list_visible(db, merchant.id)
    return list_response(
        data=[AdvertisementResponse.model_validate(ad) for ad in ads],
        total_items=len(ads),
        page_size=max(len(ads), 1),
        message="Advertisements retrieved",
    )


@router.get(
    "/{merchant_id}",
    response_model=MerchantProfileResponse,
    summary="Get merchant profile by ID",
    description="Returns merchant business profile, including active advertisements for the details screen.",
)
def get_merchant_by_id(
    merchant_id: int,
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    merchant = MerchantService.get_merchant_by_id(db=db, merchant_id=merchant_id)
    from app.services.subscription_service import SubscriptionService

    grants = SubscriptionService.get_merchant_grants(db, merchant.id, user_id=merchant.user_id)
    return MerchantService.build_merchant_response(
        merchant,
        advertisements=AdvertisementService.list_visible(db, merchant.id),
        merchant_grants=grants,
    )


@router.put(
    "/{merchant_id}",
    response_model=MerchantProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update merchant profile by ID",
    description="Updates business details, customer cashback, company fee, location, contact, social, media, or services.",
)
@router.patch(
    "/{merchant_id}",
    response_model=MerchantProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Partially update merchant profile by ID",
)
def update_merchant_by_id(
    merchant_id: int,
    data: MerchantUpdateRequest,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> MerchantProfileResponse:
    merchant = MerchantService.get_merchant_by_id(db=db, merchant_id=merchant_id)
    _assert_merchant_media_permissions(db, merchant, current_user, data=data)
    updated = MerchantService.update_merchant(db=db, merchant=merchant, data=data)
    return MerchantService.build_merchant_response(updated, include_grants=True)


@router.delete(
    "/{merchant_id}",
    response_model=GenericMessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete merchant profile by ID",
    description="Permanently deletes a merchant profile from the database.",
)
def delete_merchant_by_id(
    merchant_id: int,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> GenericMessageResponse:
    MerchantService.delete_merchant(db=db, merchant_id=merchant_id)
    return GenericMessageResponse(message=f"Merchant {merchant_id} deleted successfully.")


# ── Password Login ────────────────────────────────────────────────────────────

@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Merchant login with email or login ID and password",
    description=(
        "Authenticates a merchant with the shop email or the login ID, plus the merchant password. "
        "If no password is set, returns 403 with password_setup_required so the client "
        "can guide the user through forgot-password / reset-password to create one."
    ),
)
def merchant_login_with_password(
    login_data: MerchantLoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    from app.schemas.auth import UserLoginRequest

    return MerchantService.authenticate_merchant_login(
        db=db,
        login_data=UserLoginRequest(email=login_data.email, password=login_data.password),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="Merchant logout",
    description=(
        "Revokes the Bearer access token (and optional refresh token in body), "
        "sets logged_out_at, and records USER_LOGOUT. Same behaviour as /auth/logout and /customer/logout."
    ),
)
def merchant_logout(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security_scheme),
    body: Optional[LogoutRequest] = Body(None),
    db: Session = Depends(get_db),
) -> LogoutResponse:
    access = credentials.credentials if credentials else None
    refresh = body.refresh_token if body else None
    return AuthService.logout_request(db=db, access_token=access, refresh_token=refresh)


# ── OTP Login Flow ────────────────────────────────────────────────────────────

@router.post(
    "/login/send-otp",
    response_model=MerchantLoginOTPResponse,
    summary="Step 1 — Request merchant OTP login code",
    description=(
        "Sends a 6-digit OTP with Resend to the merchant's email. "
        "A phone number is used only to find that email. "
        "Only works for active merchant accounts."
    ),
)
def merchant_login_send_otp(
    req: MerchantLoginOTPRequest,
    db: Session = Depends(get_db),
) -> MerchantLoginOTPResponse:
    plain_otp = MerchantService.send_login_otp(db=db, email=req.email, phone=req.phone)
    target = req.email or "your email"
    mailed = bool(settings.RESEND_API_KEY and settings.RESEND_FROM_EMAIL)
    dev_otp = None if mailed else (plain_otp if settings.ENVIRONMENT == "development" else None)
    return MerchantLoginOTPResponse(
        message=(
            f"OTP sent to {target}. Please check your inbox."
            if mailed
            else f"OTP generated for {target}, but email is not configured on this server."
        ),
        expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
        dev_otp=dev_otp,
    )


@router.post(
    "/login/verify-otp",
    response_model=TokenResponse,
    summary="Step 2 — Verify OTP and receive JWT tokens",
    description=(
        "Verifies the 6-digit OTP sent to the merchant's email or phone. "
        "On success, returns a JWT access token and refresh token pair "
        "to authenticate subsequent requests."
    ),
)
def merchant_login_verify_otp(
    req: MerchantVerifyOTPLoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    return MerchantService.verify_login_otp(
        db=db, otp=req.otp, email=req.email, phone=req.phone
    )
