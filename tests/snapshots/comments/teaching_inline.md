**⚠️ HIGH · security** — Webhook handler charges twice on retry · 91% confident

> **Where** · `app/payments/webhook.py:42`
>
> - `charge = create_charge(order, amount)`

**Concept: Input validation.** Data from outside the program must be checked before the program relies on it.

**Why this matters**

Razorpay retries a webhook until it gets a 2xx. The handler creates the charge before it checks `event_id`, so a retry after a timeout charges the customer again.

**Verifier**: create_charge runs before the check.

**Hint**: Think about what a retry sends.

*Teaching mode: Ido explains and hints; it does not write the fix. Only your instructor can ask Ido for the full fix (`/ido fix`).*

*F-7Q2K1 · verified: G0 + G2 CONFIRMED*
