"""
Tubed Reporting API.

Run locally:   uvicorn app.main:app --reload --port 8000
On Render:     uvicorn app.main:app --host 0.0.0.0 --port $PORT
"""

from __future__ import annotations

import logging
import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from . import db, service
from .config import APP_NAME, CORS_ORIGINS, FEATURE_LABELS, USER_FEATURES
from .deps import current_org, current_user
from .routers import admin as admin_router
from .routers import auth as auth_router
from .routers import billing as billing_router
from .routers import records as records_router
from .routers import roster as roster_router
from .routers import superadmin as superadmin_router

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("app")

app = FastAPI(title=f"{APP_NAME} API", version="1.0.0")

# A month of roster is a few hundred kilobytes of very repetitive JSON, and it
# is read on a phone on mine signal. Compressed it is a tenth of that.
app.add_middleware(GZipMiddleware, minimum_size=1024)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=os.getenv("CORS_ORIGIN_REGEX") or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup() -> None:
    try:
        db.init_schema()
    except Exception:
        # The service still starts so /health can report the problem rather
        # than Render looping on a boot crash.
        log.exception("schema initialisation failed")


@app.on_event("shutdown")
def shutdown() -> None:
    db.close_pool()


# ── health: Render's keep-alive pings this ───────────────────────────────────

@app.get("/health", tags=["ops"])
def health():
    ok, detail = db.healthy()
    return {"status": "ok" if ok else "degraded", "service": APP_NAME, "database": detail}


@app.get("/", tags=["ops"])
def root():
    return {"service": f"{APP_NAME} API", "health": "/health", "docs": "/docs"}


# ── what the signed-in browser app needs to render itself ────────────────────

@app.get("/api/features", tags=["app"])
def features(user: dict = Depends(current_user), org: dict = Depends(current_org)):
    granted = list(user.get("features") or [])
    return {
        "access": service.access_state(org),
        "features": [
            {
                "key": key,
                "label": FEATURE_LABELS.get(key, key),
                "granted": key in granted,
            }
            for key in USER_FEATURES
        ],
    }


app.include_router(auth_router.router)
app.include_router(admin_router.router)
app.include_router(billing_router.router)
app.include_router(records_router.router)
app.include_router(roster_router.router)
app.include_router(superadmin_router.router)


# ── Razorpay: mounted only when keys are configured ──────────────────────────

def _mount_payments() -> None:
    from razorpay_kit import RazorpayConfig, RazorpayGateway, create_payment_router

    cfg = RazorpayConfig.from_env()
    if not cfg.key_id or not cfg.key_secret:
        log.warning("RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET not set — payment routes disabled")
        return

    from .deps import payments_user_id

    app.include_router(create_payment_router(
        gateway=RazorpayGateway(cfg),
        store=billing_router.store,
        get_user_id=payments_user_id,
        resolve_price=billing_router.resolve_price,
        on_paid=billing_router.on_paid,
        currency="INR",
    ))
    log.info("Razorpay payment routes mounted (key %s…)", cfg.key_id[:12])


_mount_payments()
