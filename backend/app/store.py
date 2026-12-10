"""
PaymentStore for razorpay_kit backed by psycopg3.

The kit ships a psycopg2 store; this is the same three methods on the driver the
rest of the app already uses, so there is one Postgres dependency, not two.
The `payments` table is created by app/schema.sql.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from . import db


class PgPaymentStore:
    """Implements razorpay_kit.store.PaymentStore."""

    table = "payments"

    def create(self, *, user_id: str, razorpay_order_id: str, amount_paise: int,
               currency: str, purpose: str, metadata: dict[str, Any]) -> dict:
        row = db.one(
            f"""INSERT INTO {self.table}
                  (user_id, razorpay_order_id, amount_paise, currency, purpose, metadata)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                RETURNING *""",
            (user_id, razorpay_order_id, amount_paise, currency, purpose, json.dumps(metadata)),
        )
        return dict(row) if row else {}

    def get_by_order(self, razorpay_order_id: str) -> Optional[dict]:
        row = db.one(
            f"SELECT * FROM {self.table} WHERE razorpay_order_id = %s",
            (razorpay_order_id,),
        )
        return dict(row) if row else None

    def mark_paid(self, razorpay_order_id: str, razorpay_payment_id: str) -> Optional[dict]:
        """
        Flips 'created' -> 'paid' atomically and returns the row only to the
        caller that won the race, so access is granted exactly once even when
        the browser callback and the webhook arrive together.
        """
        row = db.one(
            f"""UPDATE {self.table}
                   SET status = 'paid', razorpay_payment_id = %s, paid_at = NOW()
                 WHERE razorpay_order_id = %s AND status = 'created'
             RETURNING *""",
            (razorpay_payment_id, razorpay_order_id),
        )
        return dict(row) if row else None
