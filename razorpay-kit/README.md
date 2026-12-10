# razorpay-kit

Reusable Razorpay payment flow (FastAPI backend + any JS frontend), extracted from GATE Scorer.

```
Browser                         Your backend (razorpay_kit)            Razorpay
  │ pay()                                │                                │
  ├── POST /api/payments/create-order ──►│ resolve_price() → order.create ─►│
  │◄── {order_id, amount, key_id} ───────│ store.create(status=created)     │
  ├── Checkout popup ───────────────────────────────────────────────────►│
  │◄── {order_id, payment_id, signature} ─────────────────────────────────│
  ├── POST /api/payments/verify ────────►│ HMAC check → store.mark_paid → on_paid()
  │                                      │◄── webhook payment.captured ────│ (backup if browser closed)
  ├── POST /your/paid-endpoint ─────────►│ require_paid(order_id)          │
```

## Add it to a new project

### 1. Copy the files
- `backend/razorpay_kit/` → next to your FastAPI app
- `frontend/razorpay.js` (and `useRazorpay.js` if React) → your `src/`
- `pip install razorpay` (plus `psycopg2-binary` for Postgres)

### 2. Backend (~20 lines) — see `backend/example_app.py`
```python
from razorpay_kit import RazorpayConfig, RazorpayGateway, PostgresPaymentStore, create_payment_router, require_paid

gateway = RazorpayGateway(RazorpayConfig.from_env())
store = PostgresPaymentStore(lambda: psycopg2.connect(DATABASE_URL)); store.init_schema()

app.include_router(create_payment_router(
    gateway=gateway, store=store,
    get_user_id=my_auth_dependency,                # returns user id string
    resolve_price=lambda purpose, meta, uid: 2000, # paise; server decides price
    on_paid=lambda payment: grant_access(payment), # runs once per paid order
))
```
Gate a paid action: `require_paid(store, order_id, user_id, purpose="report")`.

### 3. Frontend
```js
import { useRazorpay } from "./useRazorpay";
const { pay, status, error } = useRazorpay({ baseUrl: API_URL, getToken, name: "My Site" });

const res = await pay({ purpose: "report", metadata: { reportId }, description: "₹20 report",
                        prefill: { email: user.email } });
if (res) await callPaidEndpoint(res.razorpay_order_id);
else if (error?.code === "VERIFY_FAILED") { /* money taken; webhook will confirm — don't ask to pay again */ }
```
No `<script>` tag needed — checkout.js loads on demand. Not using React? Use `payWithRazorpay` + `createPaymentApi` from `razorpay.js` directly.

### 4. Razorpay Dashboard
- API keys → `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` (see `.env.example`)
- Webhooks → URL `https://your-api/api/webhook/razorpay`, event `payment.captured`, secret → `RAZORPAY_WEBHOOK_SECRET`

## Customising
| Need | Where |
|---|---|
| Different products/prices | `resolve_price(purpose, metadata, user_id)` |
| Other DB (SQLite, Mongo, Supabase) | implement the 3 methods of `PaymentStore` |
| Different auth (Supabase, Clerk, sessions) | `get_user_id` dependency |
| Rate limiting | wrap with slowapi as in GATE Scorer, or put it in your gateway/proxy |
| Route paths | `prefix=`, `webhook_path=` args (and `prefix` in `createPaymentApi`) |

## Test cards (test mode)
Card `4111 1111 1111 1111`, any future expiry, any CVV. UPI: `success@razorpay`.
