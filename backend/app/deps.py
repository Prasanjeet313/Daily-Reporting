"""FastAPI dependencies: who is calling, and may they do this?"""

from __future__ import annotations

from fastapi import Depends, Header, HTTPException

from . import db, service
from .security import decode_token


def current_claims(authorization: str = Header(default="")) -> dict:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in required.")
    claims = decode_token(authorization.removeprefix("Bearer ").strip())
    if not claims:
        raise HTTPException(401, "Session expired. Please sign in again.")
    return claims


def principal(claims: dict = Depends(current_claims)) -> dict:
    """
    The live user and their organisation in one round trip.

    Read fresh on every request rather than trusted from the token, so a
    disabled account, a withdrawn feature or an expired plan takes effect
    immediately. FastAPI caches this per request, so endpoints that want both
    the user and the org still only hit the database once.
    """
    row = db.one(
        """SELECT u.id, u.org_id, u.username, u.role, u.full_name, u.email,
                  u.features, u.is_active, u.last_login_at, u.created_at,
                  o.name AS org_name, o.slug AS org_slug, o.trial_ends_at,
                  o.plan_code, o.plan_ends_at, o.created_at AS org_created_at
             FROM users u
             JOIN organisations o ON o.id = u.org_id
            WHERE u.id = %s""",
        (claims["sub"],),
    )
    if not row:
        raise HTTPException(401, "Account no longer exists.")
    if not row.get("is_active", True):
        raise HTTPException(403, "This account has been disabled by your administrator.")

    user = {k: row[k] for k in (
        "id", "org_id", "username", "role", "full_name", "email",
        "features", "is_active", "last_login_at", "created_at")}
    org = {
        "id": row["org_id"],
        "name": row["org_name"],
        "slug": row["org_slug"],
        "trial_ends_at": row["trial_ends_at"],
        "plan_code": row["plan_code"],
        "plan_ends_at": row["plan_ends_at"],
        "created_at": row["org_created_at"],
    }
    return {"user": user, "org": org}


def current_user(p: dict = Depends(principal)) -> dict:
    return p["user"]


def current_org(p: dict = Depends(principal)) -> dict:
    return p["org"]


def require_admin(p: dict = Depends(principal)) -> dict:
    """An organisation's own admin, or the product owner, who outranks them."""
    if p["user"].get("role") not in ("admin", "superadmin"):
        raise HTTPException(403, "Administrator access required.")
    return p["user"]


def require_superadmin(p: dict = Depends(principal)) -> dict:
    """
    The product owner. Deliberately independent of the subscription check: the
    owner has to be able to fix a lapsed organisation, including their own, which
    is exactly when they are locked out of everything else.
    """
    if p["user"].get("role") != "superadmin":
        raise HTTPException(403, "Super administrator access required.")
    return p["user"]


def require_active_subscription(p: dict = Depends(principal)) -> dict:
    state = service.access_state(p["org"])
    if not state["active"]:
        raise HTTPException(
            402,
            "This organisation has no active subscription. "
            "Ask your administrator to renew it from the admin console.",
        )
    return p["org"]


def require_feature(feature: str):
    """Dependency factory: gate an endpoint on one feature key."""

    def _check(p: dict = Depends(principal),
               org: dict = Depends(require_active_subscription)) -> dict:
        if feature not in (p["user"].get("features") or []):
            raise HTTPException(403, f"Your account does not have access to '{feature}'.")
        return p["user"]

    return _check


def payments_user_id(admin: dict = Depends(require_admin)) -> str:
    """
    razorpay_kit's get_user_id. Only an admin may start a payment, and the id
    recorded against the order is the admin's user id.
    """
    return str(admin["id"])
