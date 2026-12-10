"""
Minimal example. Run:
    pip install -r requirements.txt uvicorn
    set RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET / RAZORPAY_WEBHOOK_SECRET
    uvicorn example_app:app --reload
"""

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from razorpay_kit import (
    InMemoryPaymentStore,
    RazorpayConfig,
    RazorpayGateway,
    create_payment_router,
    require_paid,
)

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"],
                   allow_methods=["*"], allow_headers=["*"])

gateway = RazorpayGateway(RazorpayConfig.from_env())
store = InMemoryPaymentStore()
# Production:
#   import psycopg2, os
#   store = PostgresPaymentStore(lambda: psycopg2.connect(os.environ["DATABASE_URL"]))
#   store.init_schema()


# ── 1. Who is the user? Replace with your real auth (Supabase/Clerk/JWT/session).
def get_user_id(authorization: str = Header(default="")) -> str:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in required.")
    return authorization.removeprefix("Bearer ").strip()   # DEMO ONLY — verify your token!


# ── 2. What does it cost? Prices live on the server, in paise.
PRICES = {"report": 2000, "pro_plan": 49900}

def resolve_price(purpose: str, metadata: dict, user_id: str) -> int:
    if purpose not in PRICES:
        raise HTTPException(400, f"Unknown product '{purpose}'.")
    return PRICES[purpose]


# ── 3. What happens when someone pays? (fires once per order)
def on_paid(payment: dict) -> None:
    print(f"User {payment['user_id']} paid for {payment['purpose']} ({payment['metadata']})")


app.include_router(create_payment_router(
    gateway=gateway,
    store=store,
    get_user_id=get_user_id,
    resolve_price=resolve_price,
    on_paid=on_paid,
))


# ── 4. Gate your own paid endpoint.
class GenerateBody(BaseModel):
    razorpay_order_id: str


@app.post("/api/generate-report")
def generate_report(body: GenerateBody, authorization: str = Header(default="")):
    user_id = get_user_id(authorization)
    payment = require_paid(store, body.razorpay_order_id, user_id, purpose="report")
    return {"ok": True, "paid_order": payment["razorpay_order_id"]}
