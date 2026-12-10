"""
razorpay_kit.core
-----------------
Thin, framework-agnostic wrapper around the Razorpay SDK:
order creation + payment / webhook signature verification.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

import razorpay

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RazorpayConfig:
    key_id: str
    key_secret: str
    webhook_secret: str = ""

    @classmethod
    def from_env(cls, prefix: str = "RAZORPAY_") -> "RazorpayConfig":
        """Reads RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, RAZORPAY_WEBHOOK_SECRET."""
        return cls(
            key_id=os.getenv(f"{prefix}KEY_ID", ""),
            key_secret=os.getenv(f"{prefix}KEY_SECRET", ""),
            webhook_secret=os.getenv(f"{prefix}WEBHOOK_SECRET", ""),
        )


class RazorpayGateway:
    def __init__(self, config: RazorpayConfig):
        if not config.key_id or not config.key_secret:
            raise RuntimeError("RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET must be set.")
        self.config = config
        self._client = razorpay.Client(auth=(config.key_id, config.key_secret))

    @property
    def key_id(self) -> str:
        return self.config.key_id

    def create_order(
        self,
        amount_paise: int,
        receipt: str,
        currency: str = "INR",
        notes: Optional[dict[str, Any]] = None,
    ) -> dict:
        """Create a Razorpay order (auto-capture). Returns the order dict ('id', 'amount', ...)."""
        if amount_paise < 100:
            raise ValueError("Razorpay minimum amount is 100 paise (₹1).")
        order = self._client.order.create({
            "amount": int(amount_paise),
            "currency": currency,
            "receipt": receipt[:40],          # Razorpay max 40 chars
            "payment_capture": 1,             # auto-capture on success
            "notes": {k: str(v)[:256] for k, v in (notes or {}).items()},
        })
        log.info("Razorpay order created: %s  %s %.2f", order["id"], currency, amount_paise / 100)
        return order

    def verify_payment_signature(self, order_id: str, payment_id: str, signature: str) -> bool:
        """HMAC-SHA256 of 'order_id|payment_id' with the key secret."""
        expected = hmac.new(
            self.config.key_secret.encode(),
            f"{order_id}|{payment_id}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature or "")

    def verify_webhook_signature(self, payload_bytes: bytes, sig_header: str) -> bool:
        """
        Verify the X-Razorpay-Signature header against the raw request body.
        Fails CLOSED when no webhook secret is configured.
        """
        if not self.config.webhook_secret:
            log.error("RAZORPAY_WEBHOOK_SECRET not set — rejecting webhook.")
            return False
        expected = hmac.new(
            self.config.webhook_secret.encode(),
            payload_bytes,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig_header or "")
