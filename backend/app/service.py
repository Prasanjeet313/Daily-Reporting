"""
Organisation / user / subscription logic shared by the routers.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Optional

from fastapi import HTTPException

from . import db
from .config import (
    ADMIN_FEATURES,
    MAX_USERS_PER_ORG,
    TRIAL_DAYS,
    USER_FEATURES,
    get_plan,
)
from .security import SLUG_RE, USERNAME_RE, hash_password, password_problem

log = logging.getLogger(__name__)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (slug or "org")[:40]


# ─────────────────────────── organisations ───────────────────────────────────

def create_organisation(name: str, slug: str) -> dict:
    if not SLUG_RE.match(slug):
        raise HTTPException(400, "Organisation code must be 2-40 characters: a-z, 0-9 or '-'.")
    if db.one("SELECT id FROM organisations WHERE slug = %s", (slug,)):
        raise HTTPException(409, "That organisation code is already taken.")
    trial_ends = now() + dt.timedelta(days=TRIAL_DAYS) if TRIAL_DAYS > 0 else None
    row = db.one(
        """INSERT INTO organisations (name, slug, trial_ends_at)
           VALUES (%s, %s, %s) RETURNING *""",
        (name.strip()[:120], slug, trial_ends),
    )
    return dict(row)


def get_org(org_id: str) -> Optional[dict]:
    row = db.one("SELECT * FROM organisations WHERE id = %s", (org_id,))
    return dict(row) if row else None


def get_org_by_slug(slug: str) -> Optional[dict]:
    row = db.one("SELECT * FROM organisations WHERE lower(slug) = lower(%s)", (slug,))
    return dict(row) if row else None


def access_state(org: dict) -> dict:
    """Whether this organisation may use the product right now, and why."""
    ts = now()
    plan_ends = org.get("plan_ends_at")
    trial_ends = org.get("trial_ends_at")

    if plan_ends and plan_ends > ts:
        return {
            "active": True,
            "reason": "subscription",
            "plan_code": org.get("plan_code"),
            "expires_at": plan_ends.isoformat(),
            "days_left": (plan_ends - ts).days,
        }
    if trial_ends and trial_ends > ts:
        return {
            "active": True,
            "reason": "trial",
            "plan_code": None,
            "expires_at": trial_ends.isoformat(),
            "days_left": (trial_ends - ts).days,
        }
    return {
        "active": False,
        "reason": "expired" if (plan_ends or trial_ends) else "none",
        "plan_code": org.get("plan_code"),
        "expires_at": (plan_ends or trial_ends).isoformat() if (plan_ends or trial_ends) else None,
        "days_left": 0,
    }


# ─────────────────────────── users ───────────────────────────────────────────

def create_user(*, org_id: str, username: str, password: str, role: str = "user",
                full_name: str = "", email: Optional[str] = None,
                features: Optional[list[str]] = None) -> dict:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise HTTPException(400, "Username must be 3-40 characters: letters, digits, . _ or -")
    problem = password_problem(password or "")
    if problem:
        raise HTTPException(400, problem)
    if db.one("SELECT id FROM users WHERE org_id = %s AND lower(username) = lower(%s)",
              (org_id, username)):
        raise HTTPException(409, f"Username '{username}' already exists in this organisation.")

    if role == "user" and MAX_USERS_PER_ORG:
        count = db.one("SELECT COUNT(*) AS n FROM users WHERE org_id = %s AND role = 'user'",
                       (org_id,))
        if count and count["n"] >= MAX_USERS_PER_ORG:
            raise HTTPException(409, f"This plan allows {MAX_USERS_PER_ORG} employee accounts.")

    allowed = ADMIN_FEATURES + USER_FEATURES if role == "admin" else USER_FEATURES
    picked = [f for f in (features if features is not None else USER_FEATURES) if f in allowed]

    row = db.one(
        """INSERT INTO users (org_id, username, password_hash, role, full_name, email, features)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (org_id, username, hash_password(password), role,
         (full_name or "").strip()[:120], (email or None), picked),
    )
    return dict(row)


def find_user(org_id: str, username: str) -> Optional[dict]:
    row = db.one(
        "SELECT * FROM users WHERE org_id = %s AND lower(username) = lower(%s)",
        (org_id, username),
    )
    return dict(row) if row else None


def list_users(org_id: str) -> list[dict]:
    return [dict(r) for r in db.query(
        """SELECT id, username, role, full_name, email, features, is_active,
                  last_login_at, created_at
             FROM users WHERE org_id = %s ORDER BY role DESC, lower(username)""",
        (org_id,),
    )]


def touch_login(user_id: str) -> None:
    db.execute("UPDATE users SET last_login_at = NOW() WHERE id = %s", (user_id,))


def public_user(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "username": row["username"],
        "role": row["role"],
        "full_name": row.get("full_name", ""),
        "email": row.get("email"),
        "features": list(row.get("features") or []),
        "is_active": row.get("is_active", True),
        "last_login_at": row["last_login_at"].isoformat() if row.get("last_login_at") else None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


# ─────────────────────────── subscriptions ───────────────────────────────────

def activate_subscription(*, org_id: str, plan_code: str, amount_paise: int,
                          currency: str = "INR", razorpay_order_id: Optional[str] = None,
                          razorpay_payment_id: Optional[str] = None) -> dict:
    """
    Record a paid period and extend the organisation's access.

    Paying before the current period ends adds to the end of it rather than
    throwing away the remaining days.
    """
    plan = get_plan(plan_code)
    if not plan:
        raise HTTPException(400, f"Unknown plan '{plan_code}'.")

    org = get_org(org_id)
    if not org:
        raise HTTPException(404, "Organisation not found.")

    ts = now()
    current_end = org.get("plan_ends_at")
    start = current_end if (current_end and current_end > ts) else ts
    end = start + dt.timedelta(days=plan.days)

    sub = db.one(
        """INSERT INTO subscriptions
             (org_id, plan_code, status, period_start, period_end,
              amount_paise, currency, razorpay_order_id, razorpay_payment_id)
           VALUES (%s, %s, 'active', %s, %s, %s, %s, %s, %s)
           ON CONFLICT (razorpay_order_id) DO NOTHING
           RETURNING *""",
        (org_id, plan.code, start, end, amount_paise, currency,
         razorpay_order_id, razorpay_payment_id),
    )
    if sub is None:
        # this order was already applied (webhook and browser callback raced)
        log.info("subscription for order %s already applied", razorpay_order_id)
        existing = db.one("SELECT * FROM subscriptions WHERE razorpay_order_id = %s",
                          (razorpay_order_id,))
        return dict(existing) if existing else {}

    db.execute(
        "UPDATE organisations SET plan_code = %s, plan_ends_at = %s WHERE id = %s",
        (plan.code, end, org_id),
    )
    log.info("org %s now on '%s' until %s", org_id, plan.code, end.isoformat())
    return dict(sub)


def subscription_history(org_id: str, limit: int = 20) -> list[dict]:
    rows = db.query(
        """SELECT plan_code, status, period_start, period_end, amount_paise, currency,
                  razorpay_order_id, razorpay_payment_id, created_at
             FROM subscriptions WHERE org_id = %s
            ORDER BY created_at DESC LIMIT %s""",
        (org_id, limit),
    )
    out = []
    for r in rows:
        d = dict(r)
        for k in ("period_start", "period_end", "created_at"):
            if d.get(k):
                d[k] = d[k].isoformat()
        out.append(d)
    return out


# ─────────────────────── product owner (superadmin) ──────────────────────────
# Setting a trial or plan date by hand decides whether a customer can work at
# all, so these two functions are the only way to do it and every change is
# written to access_changes.

ACCESS_FIELDS = ("trial_ends_at", "plan_ends_at", "plan_code")


def all_organisations() -> list[dict]:
    """Every organisation with its access state and enough to judge it by."""
    rows = db.query(
        """SELECT o.*,
                  (SELECT count(*) FROM users u WHERE u.org_id = o.id)        AS users,
                  (SELECT count(*) FROM users u
                    WHERE u.org_id = o.id AND u.is_active)                    AS users_active,
                  (SELECT count(*) FROM reports r WHERE r.org_id = o.id)      AS reports,
                  (SELECT max(r.updated_at) FROM reports r
                    WHERE r.org_id = o.id)                                    AS last_report_at,
                  (SELECT count(*) FROM subscriptions s WHERE s.org_id = o.id) AS payments
             FROM organisations o
            ORDER BY o.created_at"""
    )
    out = []
    for row in rows:
        org = dict(row)
        org["access"] = access_state(org)
        for key in ("trial_ends_at", "plan_ends_at", "created_at", "last_report_at"):
            if org.get(key) is not None:
                org[key] = org[key].isoformat()
        out.append(org)
    return out


def set_access(
    org_id: str,
    changes: dict,
    actor: dict,
    note: str = "",
) -> dict:
    """
    Set an organisation's trial / plan dates by hand.

    `changes` holds any of ACCESS_FIELDS. A key that is absent is left alone; a
    key set to None clears that field. Returns the updated organisation.
    """
    org = get_org(org_id)
    if not org:
        raise HTTPException(404, "Organisation not found.")

    unknown = set(changes) - set(ACCESS_FIELDS)
    if unknown:
        raise HTTPException(400, f"Cannot set {', '.join(sorted(unknown))}.")

    applied: list[tuple[str, Optional[str], Optional[str]]] = []
    for field in ACCESS_FIELDS:          # fixed order, so the audit reads the same way
        if field not in changes:
            continue
        before, after = org.get(field), changes[field]
        if isinstance(after, dt.datetime) and after.tzinfo is None:
            after = after.replace(tzinfo=dt.timezone.utc)
        if before == after:
            continue                     # nothing to record
        applied.append((
            field,
            before.isoformat() if isinstance(before, dt.datetime) else before,
            after.isoformat() if isinstance(after, dt.datetime) else after,
        ))

    if not applied:
        return org

    with db.transaction() as cur:
        for field, _old, _new in applied:
            cur.execute(
                f"UPDATE organisations SET {field} = %s WHERE id = %s",  # noqa: S608
                (changes[field], org_id),                               # field is from ACCESS_FIELDS
            )
        for field, old, new in applied:
            cur.execute(
                """INSERT INTO access_changes
                     (org_id, changed_by, changed_by_username, field,
                      old_value, new_value, note)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (org_id, actor.get("id"), actor.get("username") or "",
                 field, old, new, (note or "").strip()[:500]),
            )

    log.info("access change on org %s by %s: %s",
             org_id, actor.get("username"),
             ", ".join(f"{f}: {o} -> {n}" for f, o, n in applied))
    return get_org(org_id)


def access_history(org_id: str, limit: int = 50) -> list[dict]:
    rows = db.query(
        """SELECT field, old_value, new_value, note,
                  changed_by_username, created_at
             FROM access_changes WHERE org_id = %s
            ORDER BY created_at DESC LIMIT %s""",
        (org_id, limit),
    )
    out = []
    for row in rows:
        item = dict(row)
        item["created_at"] = item["created_at"].isoformat()
        out.append(item)
    return out
