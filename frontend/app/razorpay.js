/**
 * razorpay.js — framework-agnostic Razorpay Checkout helper.
 *
 *   import { createPaymentApi, payWithRazorpay } from "./razorpay";
 *
 *   const api = createPaymentApi({ baseUrl: API_URL, getToken });
 *   const result = await payWithRazorpay({
 *     createOrder:   () => api.createOrder("report", { reportId: 42 }),
 *     verifyPayment: api.verifyPayment,
 *     name: "My Site",
 *     description: "Premium report",
 *     prefill: { email, name },
 *   });
 *   // result.razorpay_order_id → send to your paid endpoint
 *
 * No <script> tag needed — checkout.js is loaded on demand.
 */

const CHECKOUT_SRC = "https://checkout.razorpay.com/v1/checkout.js";
let _loadPromise = null;

export class PaymentError extends Error {
  /**
   * code: "SCRIPT_LOAD_FAILED" | "ORDER_FAILED" | "CANCELLED"
   *     | "PAYMENT_FAILED" | "VERIFY_FAILED"
   * For VERIFY_FAILED the money WAS taken — the webhook will still confirm it,
   * so tell the user to retry/refresh rather than pay again.
   */
  constructor(code, message, details) {
    super(message);
    this.name = "PaymentError";
    this.code = code;
    this.details = details;
  }
}

/** Load Razorpay checkout.js once. Resolves to window.Razorpay. */
export function loadRazorpay() {
  if (typeof window === "undefined") return Promise.reject(new Error("Browser only"));
  if (window.Razorpay) return Promise.resolve(window.Razorpay);
  if (_loadPromise) return _loadPromise;

  _loadPromise = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = CHECKOUT_SRC;
    s.async = true;
    s.onload = () =>
      window.Razorpay ? resolve(window.Razorpay) : reject(new Error("Razorpay missing"));
    s.onerror = () => {
      _loadPromise = null; // allow retry
      s.remove();
      reject(new PaymentError("SCRIPT_LOAD_FAILED", "Payment service failed to load."));
    };
    document.body.appendChild(s);
  });
  return _loadPromise;
}

/**
 * Small fetch client for the kit's backend routes.
 * getToken: async () => string | null   (your auth token, sent as Bearer)
 */
export function createPaymentApi({ baseUrl = "", getToken, prefix = "/api/payments" } = {}) {
  async function post(path, body) {
    const token = getToken ? await getToken() : null;
    const res = await fetch(`${baseUrl}${prefix}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.error || `Request failed (${res.status})`);
    return data;
  }

  return {
    /** → { order_id, amount, currency, key_id } */
    createOrder: (purpose = "default", metadata = {}) =>
      post("/create-order", { purpose, metadata }),
    /** → { verified: true, order_id } */
    verifyPayment: (payload) => post("/verify", payload),
  };
}

/**
 * Full flow: create order → open Checkout → verify on server.
 * Resolves with { razorpay_order_id, razorpay_payment_id, razorpay_signature, verification }.
 * Rejects with PaymentError.
 */
export async function payWithRazorpay({
  createOrder,
  verifyPayment,
  name,
  description,
  image,
  prefill,
  notes,
  theme = { color: "#6366f1" },
  onPaymentFailed, // optional: (razorpayError) => void — modal stays open so the user can retry
}) {
  const Razorpay = await loadRazorpay();

  let order;
  try {
    order = await createOrder();
  } catch (err) {
    throw new PaymentError("ORDER_FAILED", err.message || "Failed to initiate payment.", err);
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    let lastFailure = null;
    const done = (fn, v) => { if (!settled) { settled = true; fn(v); } };

    const rzp = new Razorpay({
      key: order.key_id,
      amount: order.amount,
      currency: order.currency || "INR",
      order_id: order.order_id,
      name,
      description,
      image,
      prefill,
      notes,
      theme,
      modal: {
        ondismiss: () =>
          done(
            reject,
            lastFailure
              ? new PaymentError("PAYMENT_FAILED", lastFailure.description || "Payment failed.", lastFailure)
              : new PaymentError("CANCELLED", "Payment was cancelled.")
          ),
      },
      handler: async (resp) => {
        const payload = {
          razorpay_order_id: resp.razorpay_order_id,
          razorpay_payment_id: resp.razorpay_payment_id,
          razorpay_signature: resp.razorpay_signature,
        };
        try {
          const verification = await verifyPayment(payload);
          done(resolve, { ...payload, verification });
        } catch (err) {
          done(
            reject,
            new PaymentError(
              "VERIFY_FAILED",
              "Payment received but verification failed. Please refresh — you won't be charged twice.",
              { ...payload, cause: err }
            )
          );
        }
      },
    });

    rzp.on("payment.failed", (resp) => {
      lastFailure = resp?.error || {};
      onPaymentFailed?.(lastFailure);
    });
    rzp.open();
  });
}
