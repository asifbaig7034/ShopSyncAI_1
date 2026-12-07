# UC-1 local account, settings and recovery contracts

Account endpoints are available only from the local machine. Owner passwords
are Argon2-hashed, sessions expire after 12 hours and bearer-token hashes are
stored instead of raw tokens. Owner login allows five attempts per email and
peer in a 15-minute window; subsequent attempts return `429` until expiry or
a successful authenticated recovery. An owner login or signup returns an
access token; recovery and password-change responses never do.

| Method and path | Request body | Result |
| --- | --- | --- |
| `POST /api/account/signup` | Owner name, business name, email, password (12–128 chars) | Creates the one real local owner and returns an owner session; further owner signups return `409`. |
| `POST /api/account/login` | Email and password | Session or generic `401`; throttled attempts return `429` without revealing whether an email exists. |
| `POST /api/account/logout` | Owner session | Revokes that session (`204`). |
| `POST /api/account/password/change` | `{ "current_password": "...", "new_password": "at-least-12-characters" }` plus real-owner session | Confirms current password, changes it, invalidates **all** owner sessions and asks owner to log in again. Wrong current password or concurrent change returns generic `400`. |

### Password recovery

| Method and path | Request body | Result |
| --- | --- | --- |
| `POST /api/account/password-reset/request` | `{ "email": "owner@example.com" }` | `200` with the same confirmation for known and unknown accounts. `503` if mail delivery is not configured, regardless of account existence. |
| `POST /api/account/password-reset/confirm` | `{ "email": "owner@example.com", "code": "...", "password": "at-least-12-characters" }` | `200` if the code was valid and unused; `400` for an invalid/expired code. After success, log in again. |

The code is emailed through server-configured SMTP, expires after 15 minutes,
and can be used once. Repeated requests for the same account are limited to
one per 60 seconds. Previous owner sessions stop working after successful
recovery. In the local prototype Mailpit receives the email; its inbox is
available at `http://127.0.0.1:8025` when the `mailpit` Compose service runs.
Mailpit does not send to a real email inbox.

### Owner policy and audit

| Method and path | Authentication | Result |
| --- | --- | --- |
| `GET /api/account/settings` | Real-owner session | Business profile, the two implemented agent switches, thresholds, approval rules and return policy. |
| `PATCH /api/account/settings` | Real-owner session, partial allowlisted fields | Saves only changed fields; rejects unknown/null/invalid values (`422`); retryable optimistic-concurrency conflict is `409`. |
| `GET /api/account/settings/audit?limit=50` | Real-owner session; `limit` 1–100 | `{ "items": [{ "id", "created_at", "changes" }] }`, newest first. Each `changes` entry is a dotted allowlisted field name; no previous values, password, email, token or free text. |

`thresholds.low_stock` is an integer from **1–1000** (default 5).
`thresholds.high_risk_score` is an integer from **1–100** (default 50).
`approval_rules.review_all_orders` is a legacy boolean (default false); it is
accepted for older clients but no longer changes order confirmation behavior.
`return_policy.return_days` is an integer from **1–90** (default 14).
These rules are passed from the owner to new UC-4 order confirmation: crossing
the low-stock threshold queues a stock event; a fraud score strictly greater
than `thresholds.high_risk_score` holds an order for the owner. Scores equal
to the threshold confirm without owner approval after customer confirmation.
Existing orders are not recalculated after changing a
rule. The account record retains only the latest **100** settings-change
events; the API returns at most **100**. See [UC-1 details](uc1-completion.md).
The owner's saved return window applies when an owner or verified customer
requests a UC-4 return/refund. It starts at the shipment time, or at order
creation for an unshipped order. Existing pending requests are not retroactively
cancelled when the setting changes. Real provider refunds still need manual
follow-up; this policy only determines whether a request is accepted for review.

### Invitation-only limited staff access

Owner-only routes: `POST /api/staff/invitations` accepts
`{ "email": "staff@example.com", "permissions": ["inventory", "orders"] }`
with either or both permissions and returns a **single-use code** shown once;
`GET /api/staff` lists staff and `POST /api/staff/{staff_id}/deactivate`
disables an account and its sessions. Staff signs up with the invite code,
name, email and password using `POST /api/staff/signup`, then uses
`POST /api/staff/login`, `GET /api/staff/me`, `POST /api/staff/logout`,
`POST /api/staff/password-reset/request` and
`POST /api/staff/password-reset/confirm` in the local `/staff` workspace.
Invites expire after **24 hours**; staff recovery requires SMTP.

Staff sessions are separate from owner sessions and cannot access owner
settings, approval, integrations or customer inbox. With `inventory`
permission, staff can `GET /api/staff/products` and
`POST /api/staff/products/{product_id}/restock`. With `orders` permission,
staff can `GET /api/staff/orders` and
`POST /api/staff/orders/{order_id}/ship` for a **confirmed** order. Restock
accepts `{ "quantity": positive_integer }`; shipment needs no request body.
Listings include only limited identifiers/status/stock data. Neither staff
permission allows creating orders, changing prices, approving refunds or
sending WhatsApp messages.

## UC-1 WhatsApp read-access check (Business Owner only)

| Method and path | Request body | Result |
| --- | --- | --- |
| `GET /api/integrations/whatsapp` | None; owner bearer session required | Current status and metadata, no access token. |
| `POST /api/integrations/whatsapp/connect` | `{ "waba_id": "123...", "phone_number_id": "456...", "access_token": "META_TOKEN" }` | Verifies the exact number through Meta, then saves an encrypted token and returns public status. |
| `POST /api/integrations/whatsapp/verify` | None; owner bearer session required | Rechecks Meta using the stored encrypted token. |
| `DELETE /api/integrations/whatsapp` | None; owner bearer session required | Removes the local connection only; does not unregister the Meta phone number. |

Public status has `status` (`not_connected`, `meta_read_verified`, or
`needs_attention`) and nullable `waba_id`, `phone_number_id`,
`display_phone_number`, `verified_name`, `verified_at`. No response includes
the access token or its ciphertext. A `meta_read_verified` status proves only
that Meta allowed this token to list that phone number at the time shown;
message sending and webhook verification require separate UC-3 setup.

## UC-3 WhatsApp messages (explicitly enabled only)

| Method and path | Authentication | Result |
| --- | --- | --- |
| `GET /api/webhooks/whatsapp` | Meta `hub.mode`, `hub.verify_token`, `hub.challenge` | Returns the exact challenge only when live mode and secrets are configured and the token matches. |
| `POST /api/webhooks/whatsapp` | Meta `X-Hub-Signature-256` HMAC over the raw body | Accepts messages/statuses for the one connected WABA and phone ID; stores and deduplicates inbound messages before `200 OK`. |
| `GET /api/conversations` and `GET /api/conversations/{id}` | UC-1 real owner session | Owner-scoped inbox and messages, including channel, opaque `customer_profile_id` and outbound delivery state. The profile stores no second copy of a phone number. |
| `POST /api/conversations/{id}/messages` | UC-1 real owner session after takeover | Local demo reply or, for eligible WhatsApp threads, a durable queued owner reply. HTTP success does not mean delivered. |
| `GET /api/customer-complaints` | UC-1 real owner session | Up to 50 owner-scoped complaint references, category and routing status; no message body or phone number in this feed. Fetching also retries any pending read-only agent notification. |
| `GET /api/integrations/whatsapp/readiness` | UC-1 real owner session | Booleans for local prerequisites; `external_meta_subscription_verified` remains false because this backend cannot confirm Meta's public callback subscription. Never returns credentials. |

Unconfigured webhooks return `503`. Invalid signatures return `403`. The
background sender calls the Meta Messages API only for the saved connected
number and eligible 24-hour customer service windows. Sending success is
`accepted` until a signed Meta delivery-status callback reports a final state.
The owner can save up to 500 characters of delivery terms in Settings; customer
answers quote these saved terms and use the UC-4 catalogue for price, stock
and suggestions. Missing terms or uncertain questions trigger owner handover.
Only the customer's own order status is returned for the exact live text
`STATUS <16-character hexadecimal order ID>` and a matching numeric sender
from a signed webhook. A different customer's order returns the same generic
not-found response as an unknown order. Signed live `ORDER` creates a draft;
`CONFIRM` applies fraud scoring and books eligible orders, while scores above
the configured threshold await owner risk approval. Return/refund requests
also await owner review. Optional local
Ollama classifies only ambiguous intent from allowlisted, non-identifying
keywords and never writes customer-facing facts or performs business actions.

## UC-2 owner chat order decisions and customer replies

| Method and path | Authorization/request | Behavior |
| --- | --- | --- |
| `POST /api/owner/chat` | Authenticated owner; `message`, optional `conversation_id`, optional `client_request_id` (8–100 safe characters), optional `review_agents` | Read-only questions use enabled LangGraph specialist handlers and return a saved combined answer. A real owner can also submit an exact `Approve order <ID>` or `Reject order <ID>` risk decision, list saved customer complaints/queries, or send `Reply to customer <conversation ID>: <text>`. Exact direct actions execute at the authenticated service boundary and are saved in the same owner chat history and UC-2 audit. |
| `GET /api/owner/chat/history?conversation_id=...` | Owner session, own chat | Restores read-only answers, direct action decisions and customer case summaries after reload; another owner's chat cannot be read. |

`client_request_id` identifies an exact request and cannot be reused for a
different message, conversation or review mode. The browser reuses it after
an uncertain response; customer reply messages also have a stable outbound
identity. Direct customer replies are private web-thread updates or queued
WhatsApp messages, not proof of delivery. Only an existing `RISK_HOLD` with a
pending fraud approval may be decided from chat. See
[owner chat examples](uc2-owner-chat-operations.md).

## UC-2 real agent activity (Business Owner only)

| Method and path | Request | Result |
| --- | --- | --- |
| `GET /api/owner/events` | Real UC-1 owner bearer session | Drains due UC-4 events, then returns the latest 30 real order/stock event records and the count still queued for retry. Synthetic demo events are excluded. |

Each event includes its type, status (`coordinated`, `unhandled`, or a
skipped/failed subscriber status), supported agent acknowledgements, and
privacy-limited details such as an order or product ID. Events are generated
only from committed UC-4 transactions; this endpoint does not execute any
refund, customer message, or price change. The older
`GET /api/owner/demo-events` remains synthetic-only.

## UC-4 private customer browser checkout (local demo)

These routes require the original guest or signed-in customer bearer session
and are available only with the loopback-only local storefront enabled. The
entered phone is unverified contact information, not an authentication token.

| Method and path | Body/session | Effect |
| --- | --- | --- |
| `POST /api/storefront/checkout/drafts` | Guest or customer session; product IDs, positive quantities, international contact phone, address, `cash_on_delivery` or `bank_transfer`, and unique `external_id` | Saves an immutable, customer-bound UC-4 `DRAFT` and a private itemized quote. No stock or sale is booked, and no WhatsApp message is sent. |
| `POST /api/storefront/checkout/{order_id}/confirm` | The same guest or customer session; no body | Confirms the quoted draft using the current owner risk threshold, or returns `RISK_HOLD` for a fraud score **strictly greater** than that threshold. Checks quote prices and stock again and books a low-risk sale exactly once. |
| `GET /api/storefront/orders` | Original guest/customer session | Lists only that session's orders and their saved status. Existing cancel, discard and return/refund routes retain the same session-bound checks. |

The original `POST /api/storefront/order-requests` still handles customer
contact inquiries and explicit WhatsApp opt-in. Without a usable signed Meta
template, an inquiry is **not** a booked or scored order; the customer can
start a fresh browser draft instead. Return/refund requests continue to
require owner review. See [customer order flow](uc4-customer-order-actions.md).

## UC-4 free local payment simulator (no gateway)

This explicitly test-only route is intended for a backend bound to loopback with
`DEMO_MODE=true`; it cannot charge a card, settle funds, call Safepay, or issue
a provider refund. It accepts no card details or API credentials.

| Method and path | Authentication/body | Effect |
| --- | --- | --- |
| `POST /api/orders/drafts`, `PATCH /api/orders/{order_id}/draft` | Real owner; `payment_method: "SANDBOX_CARD"` on an owner-origin fictional order | Select local simulation. The existing `COD` and `BANK_TRANSFER` methods remain available. The customer chat/WhatsApp flow cannot select the sandbox method. |
| `POST /api/orders/{order_id}/sandbox-payment` | Real owner; `{ "outcome": "success", "attempt_key": "unique-8-to-100-characters" }` (or use `"decline"`) | For a positive-total, confirmed, owner-origin `SANDBOX_CARD` order. Returns `{ "order": {...}, "attempt": {"id", "order_id", "outcome", "amount_cents", "created_at", "mode": "local_test"} }`. `success` saves `PAID_SANDBOX` in `order.payment_status`; `decline` keeps `UNPAID`. The amount is read from SQLite, not trusted from the request. |

The SQLite transaction stores each attempt with a per-order unique key. A
retry with the same key/outcome returns the original attempt; the same key
with a different outcome returns `409`. Paying twice or paying a draft,
cancelled, non-sandbox, or non-owner-origin order returns `409`. The existing
`SALE` entry at booking remains bookkeeping; a simulated payment never
creates a second financial `SALE`. Cancelling or approving a refund/return
for a successful test payment records `REFUNDED_SANDBOX`; this is only a
simulated status, not evidence that a provider sent money back. See
[local payment flow](uc4-payment-sandbox.md).

Safepay's separate test checkout below has its own method and payment status.
None of the local simulation endpoints above contacts Safepay.

## UC-4 Safepay sandbox test checkout (opt-in)

The real provider's sandbox is distinct from the `SANDBOX_CARD` simulator.
`SAFEPAY_SANDBOX_ENABLED=true` and private sandbox API keys plus the endpoint's
webhook secret are required. The provider URL is fixed to Safepay's sandbox;
never insert production credentials. No user-supplied price, return URL or
API key is accepted in an HTTP request.

| Method and path | Authentication/body | Effect |
| --- | --- | --- |
| `GET /api/integrations/safepay/status` | Real UC-1 owner session | Returns `{ "enabled": bool, "ready": bool }` and never returns API keys or webhook secrets. `ready` checks local configuration; it does not test Safepay connectivity or webhook delivery. |
| `POST /api/orders/drafts`, `PATCH /api/orders/{order_id}/draft` | Real UC-1 owner; `payment_method: "SAFEPAY_SANDBOX"` | Creates or edits a fictional owner-origin PKR order. Separate from `SANDBOX_CARD`. |
| `POST /api/orders/{order_id}/safepay-checkout` | Real UC-1 owner; no price or credentials in body | For a confirmed, unpaid, positive-total owner-origin `SAFEPAY_SANDBOX` order, starts or reuses a server-recorded sandbox tracker and returns `{ "checkout_url": "https://sandbox.api.getsafepay.com/embedded/?...", "order": {...} }`. Uses server-side `X-SFPY-MERCHANT-SECRET` authentication, `metadata.order_id`, and a separate short-lived `/client/passport/v1/token` response for the hosted link. |
| `POST /api/orders/{order_id}/safepay-reconcile` | Real UC-1 owner; no body | Fetches the saved tracker from Safepay's fixed sandbox API with server-only authentication and checks merchant, tracker, currency and original amount. Only a verified terminal cancelled/expired tracker can close the pending session and cancel the order; an active, failed or paid tracker without a matching signed success webhook stays pending (`409`). It cannot mark an order paid. |
| `POST /api/webhooks/safepay` | Safepay `X-SFPY-SIGNATURE` over request body; public HTTPS URL | Checks the endpoint's signing secret and saved tracker, amount, PKR currency and order before any test payment status changes. Duplicate successful notifications must not duplicate a booking. |

Creating a tracker or returning to the browser leaves payment unconfirmed.
Only a supported, signed and matching Safepay sandbox `payment.succeeded`
notification marks an order `PAID_SAFEPAY_TEST`; mismatched/unsupported
messages fail closed.
`payment.failed` may represent a retryable attempt on the same tracker, so an
unpaid checkout must be reviewed in the Safepay sandbox dashboard before
cancellation or retry. A local `SALE` is order bookkeeping, not proof of
external settlement. Cancelling an order directly while Safepay checkout is
pending returns `409`; use the
owner-only reconcile route to verify terminal cancellation/expiry instead.
A later signed success for a closed order requires manual review and cannot
silently reactivate or fulfill the cancelled order. No provider refund is sent
by this API: cancellation/return of a successful Safepay **test** payment
requires a separate manual action in Safepay's
sandbox dashboard; Safepay-side refunds and reversals are not automatically
reflected in ShopSync AI. This sandbox test flow is not complete live payment
integration. See [setup and known limits](uc4-safepay-sandbox.md).
Automated tests exercise synthetic provider responses; real sandbox API and
webhook delivery remain to be confirmed with a merchant test account.
