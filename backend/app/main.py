"""FastAPI Middleware Entrypoint for Autonomous ML Research Agent."""

import time
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import settings
from .logging_config import configure_logging, get_logger, request_id_ctx
from .routers import chat, data, auth, cache, dns
from .cache import app_cache, apply_edge_cache_headers
from .db.database import amra_db
from .queue import state_store
from .storage import storage_manager

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup & shutdown lifecycle checks."""
    configure_logging(settings.ENVIRONMENT)
    settings.validate_production_security()
    logger.info(f"AMRA v{settings.VERSION} started in {settings.ENVIRONMENT} mode")
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Agentic Middleware orchestrating arXiv, Kaggle, and FastMCP tools with Cloudflare Edge Caching and 1.1.1.1 DNS.",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_tracing_middleware(request: Request, call_next):
    """Attaches a unique X-Request-ID and measures request duration."""
    req_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
    token = request_id_ctx.set(req_id)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Response-Time-Ms"] = str(elapsed_ms)
        return response
    finally:
        request_id_ctx.reset(token)


# Enable CORS strictly for configured frontend origins. The permissive local/LAN/Pages
# regex is development-only and disabled in production (explicit allowlist only).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins(),
    allow_origin_regex=(
        None
        if settings.is_production()
        else r"https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|.*\.pages\.dev)(:\d+)?"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Adds baseline browser security headers; HSTS only on HTTPS production requests."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if settings.is_production():
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip().lower()
        if proto == "https":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response

# Register Routers
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(data.router)
app.include_router(cache.router)
app.include_router(dns.router)


@app.get("/api/health")
async def health_check(response: Response):
    """Service liveness probe with Cloudflare Edge and In-Memory Caching."""
    cache_key = "system:health_status"
    cached, hit, age = app_cache.get(cache_key)
    if hit and cached:
        apply_edge_cache_headers(response, ttl_seconds=5, is_hit=True, age_seconds=age)
        return cached

    payload = {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.ENVIRONMENT,
        "configured_provider": settings.MODEL_PROVIDER,
        "auth_enabled": settings.AUTH_ENABLED,
        "has_gemini_key": bool(settings.GEMINI_API_KEY),
        "has_groq_key": bool(settings.GROQ_API_KEY),
        "cache_tier": "Active: In-Memory RAM + Cloudflare Edge",
    }
    app_cache.set(cache_key, payload, ttl=5)
    apply_edge_cache_headers(response, ttl_seconds=5, is_hit=False)
    return payload


@app.get("/api/health/ready")
async def readiness_check():
    """Deep readiness probe checking database, Redis/state store, and object storage."""
    db_ok = amra_db.ping()
    state_status = state_store.ping()
    storage_status = storage_manager.ping()

    overall_ok = db_ok and state_status.get("healthy", False) and storage_status.get("healthy", False)
    payload = {
        "status": "ready" if overall_ok else "degraded",
        "checks": {
            "database": {"healthy": db_ok, "backend": amra_db.get_backend_name()},
            "state_queue": state_status,
            "storage": storage_status,
        },
    }
    return JSONResponse(
        content=payload,
        status_code=status.HTTP_200_OK if overall_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
