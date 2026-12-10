/**
 * useRazorpay — optional React wrapper around payWithRazorpay.
 *
 *   const { pay, status, error } = useRazorpay({
 *     baseUrl: import.meta.env.VITE_API_URL,
 *     getToken,                       // async () => token
 *     name: "My Site",
 *   });
 *
 *   const res = await pay({ purpose: "report", metadata: { id }, description: "Report", prefill });
 *   if (res) await fetch("/api/generate-report", { ...body: res.razorpay_order_id })
 *
 * status: "idle" | "processing" | "success" | "error"
 */
import { useCallback, useMemo, useState } from "react";
import { createPaymentApi, payWithRazorpay } from "./razorpay";

export function useRazorpay({ baseUrl, getToken, prefix, name, image, theme } = {}) {
  const api = useMemo(
    () => createPaymentApi({ baseUrl, getToken, prefix }),
    [baseUrl, getToken, prefix]
  );
  const [status, setStatus] = useState("idle");
  const [error, setError] = useState(null);

  const pay = useCallback(
    async ({ purpose = "default", metadata = {}, description, prefill, notes } = {}) => {
      setStatus("processing");
      setError(null);
      try {
        const result = await payWithRazorpay({
          createOrder: () => api.createOrder(purpose, metadata),
          verifyPayment: api.verifyPayment,
          name,
          image,
          theme,
          description,
          prefill,
          notes,
        });
        setStatus("success");
        return result;
      } catch (err) {
        setStatus("error");
        setError(err); // err.code tells you why (see PaymentError)
        return null;
      }
    },
    [api, name, image, theme]
  );

  return { pay, status, error, reset: () => { setStatus("idle"); setError(null); } };
}
