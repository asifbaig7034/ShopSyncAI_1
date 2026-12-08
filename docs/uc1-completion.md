# UC-1: local owner setup, limited staff and remaining scope

UC-1 runs on the root ShopSync AI FastAPI and Vite applications. It creates one
real owner account for the single-brand prototype. Passwords are Argon2-hashed;
12-hour bearer sessions store only token digests and are kept in browser
memory. Owner signup, login, recovery and settings require a persistent
MongoDB connection: set `MONGODB_URI` in the private project-root `.env` and
restart FastAPI. Without it signup, login, recovery and authenticated settings
operations return 503 instead of silently writing an account that disappears
on restart. An authenticated
owner opens **Settings** first and can switch to the workspace from there;
reloading the browser still requires signing in again because the bearer
token is deliberately kept in memory. Signup, login, logout, account recovery
and editable owner settings are local-only. Failed logins for the same email and socket peer are limited to
five per 15-minute window. Successful owner login, email recovery or an
authenticated password change clears the affected limit; changing or resetting
the owner password invalidates all previous sessions. **Settings → Change
password** requires the existing password and a distinct new password of
12–128 characters; the browser then returns to login.

## Owner policy and agent settings

The real owner can edit the business profile, enable/disable the two currently
configurable agents, and save these allowlisted order rules in **Settings**:

| Field | Accepted values | Effect on future UC-4 actions |
| --- | --- | --- |
| `thresholds.low_stock` | Integer 1–1000; default 5 | A confirmed order reducing stock across this threshold queues a low-stock event through UC-4's durable SQLite outbox. |
| `thresholds.high_risk_score` | Integer 1–100; default 50 | Only a fraud score strictly greater than this threshold enters owner review before booking. An equal score confirms after customer confirmation. |
| `approval_rules.review_all_orders` | Boolean; default false | Legacy saved setting retained for compatibility; it no longer forces ordinary orders into review. |

UC-4 receives a snapshot of the owner policy for each supported new order
action. Editing a rule does **not** recalculate existing orders, instantly
change stock, or send a WhatsApp message. The settings history contains only
an event ID, timestamp and changed field names, up to 100 latest events retained;
the owner API exposes at most 100 per request. Secrets and old/new setting
values are never included. Concurrent writes retry using a settings version
to avoid recording duplicate or misleading audit events.
WhatsApp connect, recheck, attention and local disconnect changes also append
redacted event names to this owner-only history. The integration connection
and audit event are separate MongoDB writes in this single-node prototype;
they are not an atomic multi-document transaction.

## Invited staff and scope boundary

From **Owner Settings → Staff access**, the owner chooses `inventory`,
`orders`, or both permissions, enters a staff email and creates a 24-hour
single-use invitation. The one-time code is displayed to the owner, who must
share it privately; creating an invitation does not send an email. The
invitee signs up at `http://127.0.0.1:5173/staff`, then has separate staff
login, logout and SMTP-backed password recovery. The owner can deactivate a
staff member and invalidate that person's sessions.

An `inventory` staff session can view limited product fields and add stock.
An `orders` staff session can view limited order identifiers/status and mark a
confirmed order shipped. These operations use the same local UC-4 SQLite
ledger and write an actor identifier for staff actions. Staff tokens cannot
be used as owner tokens: staff cannot enter the owner dashboard, change
policies, manage WhatsApp integrations, see customer inbox conversations,
create orders, change prices or approve refunds. These are **narrowly scoped
staff roles**; the full FR-01/FR-02 staff permissions need an explicit SRS
decision if your assessment expects additional staff workflows.

## Email and Meta connections

For a local recovery demo, start MongoDB and Mailpit and set `SMTP_HOST=127.0.0.1`
in your existing private project-root `.env`, with port 1025 unless customized.
Mailpit captures recovery messages at `http://127.0.0.1:8025` and does not
deliver to real email accounts. Sending real recovery mail requires your own
authenticated TLS SMTP provider and a suitable private deployment; configure
and test that separately. Do not put passwords, reset codes or invitation codes
in source control.

**Settings → WhatsApp Business API** can verify that a Meta access token can
list the connected phone number under the chosen WhatsApp Business Account;
the encrypted token is never returned to the frontend. A **Meta read verified**
status is not proof of send permission or a delivered message. UC-3 owns the
separate opt-in signed webhook, public HTTPS callback and live delivery
checks; see [UC-3 live WhatsApp setup](uc3-live-whatsapp.md).
**Settings → Safepay TEST MODE** displays the existing backend's read-only
sandbox configuration, including safe checkout redirect URLs. It does not
call Safepay, expose keys, connect a production payment account, or prove
that a transaction succeeded.

The Meta access token saved in MongoDB is encrypted with the stable server-side
`INTEGRATION_ENCRYPTION_KEY`; owner session tokens stored on the server are
one-way hashed. Server-side credentials supplied through a private `.env`
(for example SMTP, Gemini and payment credentials) are **not encrypted at
rest** by this prototype. `SecretStr` masks values in application output but
does not encrypt the file. The SRS requirement that *all* API keys and tokens
be encrypted at rest requires a deployment secret store or KMS and a key
rotation plan. No third-party API secret is returned in a status response;
the owner bearer session is returned once to the browser to authenticate
requests and stays in memory until logout/reload.

## Local checks on the existing Windows checkout

Keep the current `.env` and its stable integration encryption key. From the
repository root, with MongoDB started and the existing parent-folder venv:

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
npm --prefix frontend run build
```

After applying the patch, restart FastAPI and refresh the frontend. Exercise
owner login and password change (old sessions should fail), save a low-stock
threshold and check the next order/stock event, invite one staff member and
verify `/staff` only exposes the permitted stock/shipping operation. For
recovery, start `docker compose -p shopsync-ai up -d mongo mailpit`, request
a code, use Mailpit to view it, and verify it works only once. The tests use
mock Meta HTTP and a disposable Mongo-compatible database; they do **not**
prove Meta messaging, live SMTP, a public staff deployment or provider billing.

This prototype intentionally keeps account access on loopback, with the
webhook-only proxy available separately for UC-3. Instagram, Facebook,
courier and **live payment-provider** integrations remain unimplemented.
The [UC-4 local payment simulator](uc4-payment-sandbox.md) records fictional
outcomes only, while a separate [Safepay sandbox test checkout](uc4-safepay-sandbox.md)
can be configured for provider-backed **test** transactions. Neither is a
production payment or an automatic provider refund.
Completing provider integrations needs selected APIs, credentials, permission
scopes, webhook security and real end-to-end validation. UC-1 should therefore
be reported as a working local owner/limited-staff prototype, not as 100% integrated or
production-ready.
