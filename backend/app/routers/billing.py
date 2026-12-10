"""
Plans and payment.

The Razorpay flow itself comes from razorpay_kit; this module supplies the
three things it asks for: who the user is, what a plan costs (server-side) and
what happens once the money is in.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException

from .. import service
from ..config import APP_NAME, TRIAL_DAYS, USD_INR_RATE, get_plan, plan_catalogue
from ..deps import current_org, require_admin
from ..store import PgPaymentStore

log = logging.getLogger(__name__)

router = APIRouter(tags=["billing"])
store = PgPaymentStore()


@router.get("/api/plans")
def plans():
    """Public price list — the pricing page reads this, so nothing is hardcoded in the UI."""
    return {
        "currency": "INR",
        "usd_inr_rate": USD_INR_RATE,
        "trial_days": TRIAL_DAYS,
        "app_name": APP_NAME,
        "plans": plan_catalogue(),
    }


@router.get("/api/billing/subscription")
def subscription(admin: dict = Depends(require_admin), org: dict = Depends(current_org)):
    return {
        "access": service.access_state(org),
        "history": service.subscription_history(str(org["id"])),
    }


# ── the three hooks razorpay_kit needs ───────────────────────────────────────

def resolve_price(purpose: str, metadata: dict, user_id: str) -> int:
    """Price lives on the server: the browser only names the plan."""
    plan = get_plan(purpose)
    if not plan:
        raise HTTPException(400, f"Unknown plan '{purpose}'.")
    return plan.inr_paise


def on_paid(payment: dict) -> None:
    """
    Fires exactly once per order (whether /verify or the webhook got there
    first) — extend the organisation that the paying admin belongs to.
    """
    user_id = payment["user_id"]
    row = service.db.one("SELECT org_id FROM users WHERE id = %s", (user_id,))
    if not row:
        log.error("paid order %s has no user %s", payment["razorpay_order_id"], user_id)
        return
    service.activate_subscription(
        org_id=str(row["org_id"]),
        plan_code=payment["purpose"],
        amount_paise=payment["amount_paise"],
        currency=payment.get("currency", "INR"),
        razorpay_order_id=payment["razorpay_order_id"],
        razorpay_payment_id=payment.get("razorpay_payment_id"),
    )
