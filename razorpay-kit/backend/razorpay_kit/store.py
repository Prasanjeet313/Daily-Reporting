"""
razorpay_kit.store
------------------
Payment persistence. Implement the PaymentStore protocol for your own DB,
or use one of the bundled stores:

  - InMemoryPaymentStore  — dev / tests only (lost on restart)
  - PostgresPaymentStore  — psycopg2, creates its own `payments` table
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Protocol


class PaymentStore(Protocol):
    def create(
        self,
        *,
        user_id: str,
        razorpay_order_id: str,
        amount_paise: int,
        currency: str,
        purpose: str,
        metadata: dict[str, Any],
    ) -> dict: ...

    def get_by_order(self, razorpay_order_id: str) -> Optional[dict]: ...

    def mark_paid(self, razorpay_order_id: str, razorpay_payment_id: str) -> Optional[dict]:
        """
        Atomically flip status 'created' -> 'paid'.
        Return the updated row ONLY if this call did the transition, else None.
        (This is what makes on_paid fire exactly once even if /verify and the
        webhook race each other.)
        """
        ...


# ── In-memory ─────────────────────────────────────────────────────────────────

class InMemoryPaymentStore:
    def __init__(self) -> None:
        self._rows: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._next_id = 1

    def create(self, *, user_id, razorpay_order_id, amount_paise, currency, purpose, metadata):
        with self._lock:
            row = {
                "id": self._next_id,
                "user_id": user_id,
                "razorpay_order_id": razorpay_order_id,
                "razorpay_payment_id": None,
                "amount_paise": amount_paise,
                "currency": currency,
                "status": "created",
                "purpose": purpose,
                "metadata": dict(metadata),
                "created_at": datetime.now(timezone.utc),
                "paid_at": None,
            }
            self._next_id += 1
            self._rows[razorpay_order_id] = row
            return dict(row)

    def get_by_order(self, razorpay_order_id):
        row = self._rows.get(razorpay_order_id)
        return dict(row) if row else None

    def mark_paid(self, razorpay_order_id, razorpay_payment_id):
        with self._lock:
            row = self._rows.get(razorpay_order_id)
            if not row or row["status"] != "created":
                return None
            row.update(status="paid", razorpay_payment_id=razorpay_payment_id,
                       paid_at=datetime.now(timezone.utc))
            return dict(row)


# ── Postgres (psycopg2) ───────────────────────────────────────────────────────

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS {table} (
    id                  SERIAL PRIMARY KEY,
    user_id             TEXT        NOT NULL,
    razorpay_order_id   TEXT        NOT NULL UNIQUE,
    razorpay_payment_id TEXT,
    amount_paise        INTEGER     NOT NULL,
    currency            TEXT        NOT NULL DEFAULT 'INR',
    status              TEXT        NOT NULL DEFAULT 'created',
    purpose             TEXT        NOT NULL DEFAULT 'default',
    metadata            JSONB       NOT NULL DEFAULT '{{}}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    paid_at             TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_{table}_user ON {table}(user_id);
"""


class PostgresPaymentStore:
    """
    `connect` is any zero-arg callable returning a psycopg2 connection, e.g.
        lambda: psycopg2.connect(DATABASE_URL)
    or your pool's getconn. Connections are closed after each call unless
    you pass `release=pool.putconn`.
    """

    def __init__(
        self,
        connect: Callable[[], Any],
        table: str = "payments",
        release: Optional[Callable[[Any], None]] = None,
    ):
        if not table.isidentifier():
            raise ValueError("table must be a plain identifier")
        self._connect = connect
        self._release = release
        self.table = table

    def _run(self, sql: str, params: tuple = (), fetch: bool = True):
        from psycopg2.extras import RealDictCursor

        conn = self._connect()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, params)
                return cur.fetchone() if fetch else None
        finally:
            (self._release or (lambda c: c.close()))(conn)

    def init_schema(self) -> None:
        self._run(POSTGRES_SCHEMA.format(table=self.table), fetch=False)

    def create(self, *, user_id, razorpay_order_id, amount_paise, currency, purpose, metadata):
        row = self._run(
            f"""INSERT INTO {self.table}
                  (user_id, razorpay_order_id, amount_paise, currency, purpose, metadata)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                RETURNING *""",
            (user_id, razorpay_order_id, amount_paise, currency, purpose, json.dumps(metadata)),
        )
        return dict(row)

    def get_by_order(self, razorpay_order_id):
        row = self._run(
            f"SELECT * FROM {self.table} WHERE razorpay_order_id = %s",
            (razorpay_order_id,),
        )
        return dict(row) if row else None

    def mark_paid(self, razorpay_order_id, razorpay_payment_id):
        row = self._run(
            f"""UPDATE {self.table}
                   SET status = 'paid', razorpay_payment_id = %s, paid_at = NOW()
                 WHERE razorpay_order_id = %s AND status = 'created'
             RETURNING *""",
            (razorpay_payment_id, razorpay_order_id),
        )
        return dict(row) if row else None
