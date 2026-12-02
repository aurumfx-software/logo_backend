import os
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.cors_policy import apply_cors_headers, cors_middleware_settings, is_origin_allowed
from app.core.security import decode_token
from app.api.deps import resolve_access_token
from app.db.database import SessionLocal
from app.services.activity_log_service import ActivityLogService
from starlette.concurrency import run_in_threadpool
import app.db.models  # Ensure all SQLAlchemy models are registered


def _cors_settings() -> dict:
    return cors_middleware_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio

    from app.services.wallet_ws_manager import wallet_ws_manager

    wallet_ws_manager.bind_event_loop(asyncio.get_running_loop())
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description="Trial Backend & Authentication API for LOGO — Local Service & Merchant Discovery Platform.",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

# CORS must not combine allow_origins=["*"] with allow_credentials=True (browser blocks preflight).
_cors = _cors_settings()


@app.middleware("http")
async def log_api_request(request: Request, call_next):
    """Record every versioned HTTP API request without storing request data or credentials."""
    path = request.url.path
    should_log = path.startswith(f"{settings.API_V1_STR.rstrip('/')}/") and request.method != "OPTIONS"
    if not should_log:
        return await call_next(request)

    started_at = time.perf_counter()
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        try:
            token = resolve_access_token(request, None)
            user_id = None
            if token:
                try:
                    payload = decode_token(token)
                    if payload.get("type") == "access" and payload.get("sub"):
                        user_id = int(payload["sub"])
                except Exception:
                    user_id = None

            route = request.scope.get("route")
            endpoint_path = getattr(route, "path", path)
            details = {
                "method": request.method,
                "path": endpoint_path,
                "status_code": response.status_code if response is not None else 500,
                "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }
            client_ip = request.client.host if request.client else None
            await run_in_threadpool(
                _save_api_activity,
                user_id,
                request.method,
                details,
                client_ip,
            )
        except Exception:
            # Activity logging must never change the API response.
            pass


def _save_api_activity(user_id, method, details, client_ip):
    db = SessionLocal()
    try:
        ActivityLogService.log_activity(
            db=db,
            action=f"API_{method.upper()}",
            entity_type="API_REQUEST",
            user_id=user_id,
            details=details,
            ip_address=client_ip,
        )
    except Exception:
        db.rollback()
    finally:
        db.close()


@app.middleware("http")
async def ensure_cors_headers(request: Request, call_next):
    """
    Guarantees Access-Control-Allow-Origin on API responses when the Origin is allowed.
    Browsers hide response bodies without this header (CORS Missing Allow Origin).
    """
    origin = request.headers.get("origin")

    if request.method == "OPTIONS" and origin and is_origin_allowed(origin):
        response = Response(status_code=200)
        apply_cors_headers(response, origin)
        response.headers["Access-Control-Allow-Methods"] = request.headers.get(
            "access-control-request-method", "*"
        )
        requested_headers = request.headers.get("access-control-request-headers")
        if requested_headers:
            response.headers["Access-Control-Allow-Headers"] = requested_headers
        else:
            response.headers["Access-Control-Allow-Headers"] = "*"
        response.headers["Access-Control-Max-Age"] = "86400"
        if request.headers.get("access-control-request-private-network", "").lower() == "true":
            response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response

    response = await call_next(request)
    if origin and is_origin_allowed(origin):
        if not response.headers.get("access-control-allow-origin"):
            apply_cors_headers(response, origin)
    response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


class _PrivateNetworkHeaderMiddleware:
    """Lets Chrome preflights from localhost succeed against this public API."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_headers = {
            k.decode("latin1").lower(): v.decode("latin1")
            for k, v in scope.get("headers") or []
        }
        allow_private = request_headers.get("access-control-request-private-network", "").lower() == "true"

        async def send_wrapper(message):
            if allow_private and message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                already = any(name.lower() == b"access-control-allow-private-network" for name, _value in headers)
                if not already:
                    headers.append((b"access-control-allow-private-network", b"true"))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


# Original stack order (PrivateNetwork outermost) — worked with sslip + Vite before.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors["allow_origins"],
    allow_origin_regex=_cors["allow_origin_regex"],
    allow_credentials=_cors["allow_credentials"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
    max_age=86400,
    allow_private_network=True,
)
app.add_middleware(_PrivateNetworkHeaderMiddleware)

# Standardized Error Exception Handlers
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    msg = exc.detail if isinstance(exc.detail, str) else "HTTP Exception"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "message": msg,
            "detail": exc.detail,
            "data": None,
            "errors": [exc.detail] if isinstance(exc.detail, str) else exc.detail,
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Return JSON (so CORSMiddleware can attach headers) instead of plain-text 500."""
    if isinstance(exc, HTTPException):
        raise exc
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "success": False,
            "message": "Internal server error",
            "detail": str(exc),
            "data": None,
            "errors": [str(exc)],
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    error_messages = [f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in errors]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "success": False,
            "message": "Request validation failed",
            "detail": error_messages,
            "data": None,
            "errors": error_messages,
        },
    )


# Ensure upload directories exist and mount static files
os.makedirs(os.path.join("uploads", "avatars"), exist_ok=True)
os.makedirs(os.path.join("uploads", "logos"), exist_ok=True)
os.makedirs(os.path.join("uploads", "merchants", "photos"), exist_ok=True)
os.makedirs(os.path.join("uploads", "merchants", "videos"), exist_ok=True)
os.makedirs(os.path.join("uploads", "merchants", "documents"), exist_ok=True)
os.makedirs(os.path.join("uploads", "categories", "icons"), exist_ok=True)
app.mount("/static", StaticFiles(directory="uploads"), name="static")

# Include v1 API router
app.include_router(api_router, prefix=settings.API_V1_STR)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=settings.APP_NAME,
        version="1.0.0",
        description="Trial Backend & Authentication API for LOGO — Local Service & Merchant Discovery Platform.",
        routes=app.routes,
    )

    # Ensure Bearer JWT Authentication is visible in Swagger UI
    openapi_schema["components"] = openapi_schema.get("components", {})
    openapi_schema["components"]["securitySchemes"] = {
        "HTTPBearer": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "Enter your Bearer access token received from /api/v1/auth/login",
        }
    }

    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


@app.get("/", tags=["Root"], include_in_schema=False)
def root():
    return {
        "service": settings.APP_NAME,
        "docs": "/docs",
    }
