# Self-serve teams, plans and billing

Ido can run in two ways:

- **Operator-run** (the default, `IDO_SELF_SERVE_ENABLED=false`): an administrator creates users
  with `ido users create`. No plans, no billing; only the cost caps apply. Nothing in this
  document changes that.
- **Self-serve** (`IDO_SELF_SERVE_ENABLED=true`): a team goes from "install the GitHub App" to
  "first review" without an administrator, on the Free plan, and can subscribe to the Team plan.

Billing is **test mode only** unless the founder sets `IDO_BILLING_LIVE=1` (see "Going live").

## How a team signs up

1. Someone installs the Ido GitHub App on their account or organisation. GitHub sends a signed
   `installation.created` webhook. Ido registers the repositories, creates a **team** (one per
   installation) and makes the installer (the webhook's `sender`, matched by GitHub's **numeric
   account id**, never the login) the team's **admin**.
2. The admin signs in to the dashboard with GitHub and opens **Team**: a checklist (App installed,
   repositories selected, first pull request reviewed, teammates invited), the plan and usage,
   people and repositories.
3. The admin invites teammates by GitHub username. Ido looks up the account's numeric id at that
   moment and ties the invite to it. The teammate joins at their next "Sign in with GitHub";
   a renamed login re-registered by someone else cannot use the invite. Invites expire after
   `IDO_INVITE_DAYS` (default 14).
4. Team roles, chosen on the invite (default **member**):
   - **admin**: people, covered repository, plan and payment, the teaching view;
   - **instructor**: the teaching (faculty) view, plus everything a member sees;
   - **member**: sees and resolves findings of the team's repositories; no teaching view;
   - **student**: sees only their OWN pull requests (matched by GitHub numeric id), no team-wide
     totals (spend, acceptance), and in the teaching view only their own record.
   All get the REVIEWER role on the team's repositories only. Self-serve never grants REPO_ADMIN
   (the operator's role). In a college team, invite students as **student**: as members they
   would see every classmate's pull requests.

The browser install callback (`/repositories/install-callback`) never creates a team: its
installation id comes from a browser redirect and is untrusted.

A team belongs to the GitHub **account** (its numeric id), not to one installation id. Uninstalling
and reinstalling the App (which gives a new installation id) brings back the same team with this
month's usage and its subscription: reinstalling never resets the Free quota. People do not come
back on their own (they may have left): only the installer returns, as admin; former members are
listed as "to confirm" and return only when an admin confirms them; invites open before the
uninstall are revoked. If the paid plan was set to end by the uninstall, the admin can **Resume
subscription**: Stripe un-cancels it; Razorpay cannot undo a scheduled cancellation, so Ido opens a
new subscription that starts when the paid period ends (Razorpay `start_at`; no day paid twice).
Switching provider while a plan is ending works the same way (Razorpay `start_at`, Stripe
`subscription_data[trial_end]` at the old period end; Stripe needs at least 48 hours, so with less
left Ido asks the admin to subscribe after the plan ends). If the end of the paid period is not
known yet, Ido refuses rather than start a second subscription at once.

Sign-in needs "Sign in with GitHub" configured ([configuration.md](configuration.md)).

## Plans

Plans are rows in the `plans` table (seeded by migration `billing_0001`); change a limit with an
`UPDATE plans ...`, no deploy needed.

| Plan | Price | Limits |
|---|---|---|
| Free | 0 | 50 reviews per month, 1 repository (the admin picks which; default the first registered) |
| Team | **₹699 per seat per month** (India, Razorpay: UPI and cards) or **$15 per seat per month** (elsewhere, Stripe: cards) | 200 reviews per seat per month, pooled across the team; every repository |

**Why per seat, not per installation.** The cost of serving Ido grows with the number of people
opening pull requests (about 120 reviews per developer per month, ~$0.012 each on the default
model: ~$1.42 per developer-month in model cost, docs: startup pack section 4). A flat price per
installation would charge a two-person team and a fifty-person organisation the same, so it is
either too dear for small teams or loss-making for large ones. Per seat matches the cost, matches
the market (CodeRabbit, Sourcery, Bito all price per developer) and keeps the margin the pricing
model was built on (about 68% in India, about 84% at $15). The seat count is what the admin buys;
Ido does not add seats by itself. The review allowance (200 x seats) has headroom over the ~120
reviews per developer the model assumes.

**Over the limit: pause, never charge.** When a team has used its month's reviews (or a pull
request is in a repository its plan does not cover), the worker does not run the review and does
not count it. The PR gets **one** comment per month saying reviews are paused, when they resume
(the 1st of next month, UTC) and that nothing was charged; the dashboard shows a banner. The comment names no team, plan or
repository (pull requests on public repositories are public); the details are on the dashboard.
One-click fix previews are refused in the same situation. Ido never bills overage. The existing cost caps
(`IDO_MAX_USD_*`) still apply to every review a plan allows.

A review is counted after the repository config and model routing are loaded, just before the
review runs (a retried job is counted once). A review that made no model call (static-only, cost
cap reached, repository disabled, or a failure before the first call) is given back.

## Subscription states

| State | Plan the team gets | Dashboard |
|---|---|---|
| `pending` | Free (checkout opened, nothing paid) | upgrade form |
| `active` | Team, with the seats the provider reports | seats, cancel |
| `past_due` (only from `active`; a failed first payment stays `pending`) | Team for `IDO_BILLING_GRACE_DAYS` (default 7) while the provider retries, then Free | "payment failed" banner |
| `cancelled` | Team until the end of the paid period, then Free; final (a late "active" never revives it) | "ends on" banner |

Only a signed provider webhook changes these. Asking for a checkout, a seat change or a cancel
only asks the provider; the dashboard shows the change when the webhook arrives.

- **Seat changes** never charge mid-month: Razorpay applies them at the next renewal
  (`schedule_change_at=cycle_end`); Stripe updates the quantity with `proration_behavior=none`
  (the next invoice uses the new count).
- **Cancel** is "at the end of the paid period" on both providers.
- **Uninstall**: the team is marked removed and its subscription is cancelled at the provider
  (end of period). A checkout link paid after the uninstall is cancelled the moment its webhook
  arrives.
- **Checkouts**: asking again within an hour for the same seats and currency returns the same
  open checkout page (no second payable link); a different one is refused until the hour passes.
- **Two paid subscriptions** (an older open checkout paid too): activations of one team are
  serialised on the team row. Ido keeps the healthy one (active over past_due, then the older),
  cancels the other at the provider at once (no renewal) and records a **refund owed**: an
  error-level log line, a banner for the team's admins, and an entry in
  `GET /api/v1/billing/refunds` (operators: REPO_ADMIN with access to every repository). It stays
  open until an operator issues the refund and calls `POST /api/v1/billing/refunds/{id}/handled`.
  A subscription that is set to end is not a duplicate (a team that re-subscribed lets it run out).

## Setting up billing in test mode

Everything below uses test accounts; no real money moves.

### Razorpay (INR)

1. Razorpay Dashboard, **Test Mode** on. Settings > API Keys > generate a test key
   (`rzp_test_...`).
2. Subscriptions > Plans > create a plan: monthly, ₹699, "per seat" in the description. Copy its
   id (`plan_...`). The amount charged is this plan's amount; keep it equal to
   `plans.price_inr_paise` (69900), which is what the dashboard shows.
3. Settings > Webhooks > add `https://<ido host>/api/v1/webhooks/billing/razorpay`, a secret you
   generate, and the events `subscription.authenticated`, `subscription.activated`,
   `subscription.charged`, `subscription.pending`, `subscription.halted`,
   `subscription.cancelled`, `subscription.completed`, `subscription.updated`,
   `subscription.paused`, `subscription.resumed`.
4. Env: `IDO_RAZORPAY_KEY_ID`, `IDO_RAZORPAY_KEY_SECRET`, `IDO_RAZORPAY_WEBHOOK_SECRET`,
   `IDO_RAZORPAY_PLAN_ID_TEAM`.

### Stripe (USD)

1. Stripe Dashboard in **Test mode**. Developers > API keys: the secret key (`sk_test_...`, or a
   restricted key `rk_test_...` with write access to Checkout Sessions and Subscriptions).
2. Product catalogue > add product "Ido Team", recurring monthly price $15, per unit. Copy the
   price id (`price_...`); keep it equal to `plans.price_usd_cents` (1500).
3. Developers > Webhooks > add endpoint `https://<ido host>/api/v1/webhooks/billing/stripe`
   with `checkout.session.completed`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`,
   `invoice.payment_failed`. Copy the signing secret (`whsec_...`).
4. Env: `IDO_STRIPE_SECRET_KEY`, `IDO_STRIPE_WEBHOOK_SECRET`, `IDO_STRIPE_PRICE_ID_TEAM`.

### Both

- `IDO_BILLING_RETURN_URL`: where the hosted checkout sends the browser back, e.g.
  `https://<dashboard>/#/team`.
- Restart the API. `GET /api/v1/billing/config` shows each provider's state: `ok`,
  `not_configured` (a setting is missing), `refused_live` (a live key without
  `IDO_BILLING_LIVE=1`) or `invalid_key` (not a recognisable secret key).
- Webhook answers: `200` applied / duplicate / stale / ignored; `409` only for an event that
  carries Ido's own team id, matches no row yet and is less than an hour old (Stripe can send
  subscription events before `checkout.session.completed`): it is not stored, so the provider
  retries it. Anything else that matches nothing (a subscription made in the provider's
  dashboard, another product on a shared account) is stored as ignored and answered 200, so the
  provider never disables the endpoint. One with Ido's team id still unmatched after the hour is
  an operator alert (error log, `billing_unmatched_event` audit event).
- With no keys at all, the Team page says "Billing is not configured" and everything else works on
  the Free plan.
- Test payments: Stripe test card `4242 4242 4242 4242`; Razorpay test cards and the test UPI id
  `success@razorpay` (see each provider's test-mode docs). Watch the webhook deliveries in the
  provider's dashboard: each should answer `200 {"status": "applied"}` (or `duplicate` on retry).

## UNVERIFIED against the real provider APIs

The tests use fake provider APIs (no network). These behaviours follow the providers' public
documentation but have **not** been run against the real APIs; check each in test mode before
going live:

| Behaviour | Where | How to check in test mode |
|---|---|---|
| Razorpay `start_at` delays the first charge of a new subscription | `RazorpayProvider.create_checkout` | Cancel a test subscription (Team page), press Resume, pay with a test card: the dashboard should show no charge until the old `current_end` |
| Razorpay cancel with `cancel_at_cycle_end: 1` keeps the plan to period end; `0` ends it at once | `RazorpayProvider.cancel` | Cancel from the Team page; the subscription stays `active` until its end and then sends `subscription.cancelled`. Create a duplicate (two checkouts paid) and confirm the extra one ends at once |
| Razorpay `PATCH /subscriptions/{id}` with `schedule_change_at: cycle_end` changes seats at renewal | `update_seats` | Change seats; the next invoice uses the new quantity, the current one is unchanged |
| Stripe `subscription_data[trial_end]` at the old period end; Stripe's 48-hour minimum | `StripeProvider.create_checkout` | Switch from a test Razorpay plan with more and with less than two days left |
| Stripe `cancel_at_period_end=false` resumes; `DELETE /subscriptions/{id}` ends at once | `resume`, `cancel` | Cancel, then Resume; check `customer.subscription.updated` shows `cancel_at_period_end: false` |
| Stripe invoices carry `parent.subscription_details.subscription` (newer API versions) | `verify_and_parse` | Watch an `invoice.paid` delivery: Ido answers `applied`, not `ignored` |
| Webhook retry behaviour on `409` (Stripe retries for days, Razorpay for about 24 h) | `billing_webhook` | Send a test event before checkout completes; it should succeed on a later retry |

## Going live (the founder's decision)

Turning on real charges is not an engineering default. Before `IDO_BILLING_LIVE=1`:

1. Business: Razorpay account KYC complete and Subscriptions enabled; Stripe account activated
   (for India-registered businesses, Stripe's export rules and GST invoicing apply); a refund and
   cancellation policy, terms and privacy pages published (both providers require them).
2. Decide the prices once more and create the **live** Razorpay plan and Stripe price; update the
   `plans` rows if the displayed prices change.
3. Replace the test keys with live ones (`rzp_live_...`, `sk_live_...`), new webhook endpoints and
   secrets in live mode, in the server env file only (mode 600, never git).
4. Set `IDO_BILLING_LIVE=1`, restart, check `GET /api/v1/billing/config` says `"live": true`.
5. Make one real ₹1/$1 test (a temporary plan/price) and refund it.

Without `IDO_BILLING_LIVE=1`, live keys are refused: the provider stays off (logged), checkouts
answer 503 and webhooks 404.

## Refunds and cancellations

- **Cancel**: the team admin presses "Cancel plan" (or the operator cancels in the provider's
  dashboard). The plan stays on until the paid period ends, then the team is on Free. Nothing
  further is charged.
- **Refund**: issued from the provider's dashboard (Razorpay: Payments > the payment > Refund;
  Stripe: Payments > the charge > Refund). Ido does not issue refunds itself. If a refund should
  also end the plan at once, cancel the subscription immediately in the provider's dashboard; the
  `cancelled` webhook updates Ido.
- **Duplicate subscription**: cancel the newer one in the provider's dashboard and refund its
  charge.
- Every money change is in the audit log: `billing_checkout_created`, `billing_seats_requested`,
  `billing_cancel_requested`, `billing_subscription_status`, `billing_auto_cancel`,
  `billing_duplicate_subscription`; every webhook is a row in `billing_events` (provider, event id,
  body hash, outcome).
