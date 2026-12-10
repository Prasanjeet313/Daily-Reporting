"""
razorpay_kit.router
-------------------
Drop-in FastAPI router:

    POST {prefix}/create-order   -> create order (price decided SERVER-side)
    POST {prefix}/verify         -> verify checkout signature, mark paid
    POST {webhook_path}          -> Razorpay webhook (backup confirmation)

Plus `require_paid()` to gate your own endpoints on a verified order.
"""

from __future__ import annotations

import inspect
import json
import logging
import uuid
from typing import Any, Awaitable, Callable, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .core import RazorpayGateway
from .store import PaymentStore

log = logging.getLogger(__name__)


class CreateOrderBody(BaseModel):
    purpose: str = "default"                         # e.g. "pro_plan", "report"
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerifyBody(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


# resolve_price(purpose, metadata, user_id) -> amount in paise.
# Raise HTTPException(400, ...) to refuse (unknown product, invalid metadata...).
PriceResolver = Callable[[str, dict, str], int]
OnPaid = Callable[[dict], Union[None, Awaitable[None]]]


async def _maybe_await(result):
    if inspect.isawaitable(result):
        await result


def create_payment_router(
    *,
    gateway: RazorpayGateway,
    store: PaymentStore,
    get_user_id: Callable[..., Any],
    resolve_price: PriceResolver,
    on_paid: Optional[OnPaid] = None,
    currency: str = "INR",
    prefix: str = "/api/payments",
    webhook_path: str = "/api/webhook/razorpay",
    receipt_prefix: str = "rcpt",
) -> APIRouter:
    """
    get_user_id   FastAPI dependency returning the signed-in user's id (str).
    resolve_price Server-side pricing. NEVER trust an amount sent by the browser.
    on_paid       Called once per order when it becomes paid (sync or async),
                  receives the payment row. Use it to grant access / credits.
    """
    router = APIRouter()

    async def _fire_paid(row: Optional[dict]):
        if row and on_paid:
            try:
                await _maybe_await(on_paid(row))
            except Exception:
                log.exception("on_paid hook failed for order=%s", row.get("razorpay_order_id"))

    @router.post(f"{prefix}/create-order")
    def create_order(body: CreateOrderBody, user_id: str = Depends(get_user_id)):
        amount = int(resolve_price(body.purpose, body.metadata, user_id))
        receipt = f"{receipt_prefix}_{uuid.uuid4().hex[:12]}"
        try:
            order = gateway.create_order(
                amount, receipt, currency=currency,
                notes={"user_id": user_id, "purpose": body.purpose},
            )
        except Exception as exc:
            log.error("Razorpay order creation failed: %s", exc)
            raise HTTPException(502, "Failed to create payment order. Try again.")

        store.create(
            user_id=user_id,
            razorpay_order_id=order["id"],
            amount_paise=amount,
            currency=currency,
            purpose=body.purpose,
            metadata=body.metadata,
        )
        return {
            "order_id": order["id"],
            "amount": amount,
            "currency": currency,
            "key_id": gateway.key_id,
        }

    @router.post(f"{prefix}/verify")
    async def verify(body: VerifyBody, user_id: str = Depends(get_user_id)):
        if not gateway.verify_payment_signature(
            body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature
        ):
            raise HTTPException(400, "Payment signature verification failed.")

        payment = store.get_by_order(body.razorpay_order_id)
        if not payment:
            raise HTTPException(404, "Payment record not found.")
        if payment["user_id"] != user_id:
            raise HTTPException(403, "Payment does not belong to this account.")

        if payment["status"] != "paid":
            updated = store.mark_paid(body.razorpay_order_id, body.razorpay_payment_id)
            await _fire_paid(updated)
            log.info("Payment verified: order=%s user=%s", body.razorpay_order_id, user_id)

        return {"verified": True, "order_id": body.razorpay_order_id}

    @router.post(webhook_path)
    async def webhook(request: Request):
        raw = await request.body()
        if not gateway.verify_webhook_signature(raw, request.headers.get("X-Razorpay-Signature", "")):
            raise HTTPException(400, "Invalid webhook signature.")
        try:
            event = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "Invalid JSON body.")

        if event.get("event") in ("payment.captured", "order.paid"):
            entity = event.get("payload", {}).get("payment", {}).get("entity", {})
            order_id, payment_id = entity.get("order_id"), entity.get("id")
            if order_id and payment_id and store.get_by_order(order_id):
                await _fire_paid(store.mark_paid(order_id, payment_id))
                log.info("Webhook confirmed order=%s", order_id)

        return {"received": True}

    return router


def require_paid(
    store: PaymentStore,
    razorpay_order_id: Optional[str],
    user_id: str,
    purpose: Optional[str] = None,
) -> dict:
    """Use inside your own endpoints before doing the paid work."""
    if not razorpay_order_id:
        raise HTTPException(402, "Payment required.")
    payment = store.get_by_order(razorpay_order_id.strip())
    if not payment:
        raise HTTPException(400, "Payment record not found. Please pay first.")
    if payment["user_id"] != user_id:
        raise HTTPException(403, "Payment does not belong to this account.")
    if payment["status"] != "paid":
        raise HTTPException(402, "Payment not verified. Please complete payment first.")
    if purpose and payment["purpose"] != purpose:
        raise HTTPException(400, "This payment was made for a different item.")
    return payment
