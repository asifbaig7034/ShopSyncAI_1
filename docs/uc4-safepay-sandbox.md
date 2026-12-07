# UC-4: Safepay sandbox test checkout

This is an **optional provider-backed test**, distinct from the no-account
[local payment simulator](uc4-payment-sandbox.md). A Safepay sandbox account
does not move real money. This integration never calls Safepay's production
API, never collects a card number in ShopSync AI, and cannot be used for live
payment collection. Only use Safepay's official test card information inside
the hosted test checkout. Production onboarding and fees are separate.
The automated tests mock Safepay; a real sandbox checkout and live webhook
still need an account-level end-to-end test before describing this integration
as working with your account. It is not 100% complete or production-ready.

The sandbox flow needs **three** values: the sandbox public merchant API
key, private API secret key (both under Safepay **Developer → API**) and an
endpoint-specific webhook signing secret (shown after creating an endpoint
under **Developer → Endpoints/Webhooks**). These are different from Meta's
WhatsApp access token, verify token and app secret. Never put Safepay keys in
the React frontend, Git, screenshots, chat messages or command arguments.
Keep your existing `.env` file and add only these lines with your own values:

```dotenv
SAFEPAY_SANDBOX_ENABLED=false
SAFEPAY_SANDBOX_API_KEY=your_sandbox_public_api_key
SAFEPAY_SANDBOX_SECRET_KEY=your_sandbox_private_api_key
SAFEPAY_SANDBOX_WEBHOOK_SECRET=
```

The public merchant API key identifies the sandbox merchant; the private API
secret authenticates Safepay API calls, and the separate endpoint secret
verifies webhook signatures. Safepay's
[current API key guide](https://safepay-docs.netlify.app/developers/safepay/api-keys/)
explains where to find or rotate each key. Do not enable checkout until the
webhook endpoint, public HTTPS return/cancel URLs and the signing secret are
ready. The two return pages are informational only; a browser redirect or customer screenshot
is not proof of payment. ShopSync AI marks
the order paid only after a supported signed notification matches the stored
Safepay tracker, order, exact PKR amount and currency. Safepay's
[Express Checkout guide](https://safepay-docs.netlify.app/build-your-integration/express-checkout/)
requires a server-side payment tracker (`metadata.order_id`), a short-lived
authentication token from `/client/passport/v1/token` and a hosted sandbox
`/embedded/` checkout URL carrying that token. The checkout API uses
`X-SFPY-MERCHANT-SECRET` for authentication.
Never construct a checkout link from a tracker alone or expose API secrets
in a browser.

## Publish only Safepay test callbacks

Run the ShopSync AI backend privately on `127.0.0.1:8000` as usual. The
restricted proxy binds to `127.0.0.1:8787`: it forwards the WhatsApp webhook,
the signed Safepay POST webhook and **GET-only** informational Safepay return
and cancel routes to the private backend. It does not forward owner login,
orders, or admin API routes. In a second PowerShell terminal at the repository
root:

```powershell
..\.venv\Scripts\python.exe -m uvicorn backend.scripts.whatsapp_webhook_proxy:app --host 127.0.0.1 --port 8787 --no-access-log
```

If `cloudflared-windows-amd64.exe` is already in Downloads, use a third
PowerShell terminal and keep it open during the test:

```powershell
$cloudflaredExe = Join-Path $env:USERPROFILE 'Downloads\cloudflared-windows-amd64.exe'
& $cloudflaredExe tunnel --url http://127.0.0.1:8787
```

Use the `https://...trycloudflare.com` hostname printed by **this running**
tunnel. Set both URLs in the private project-root `.env` with that exact
hostname (replace the `YOUR_CURRENT_TUNNEL` placeholder; do not include the
angle brackets):

```dotenv
SAFEPAY_SANDBOX_RETURN_URL=https://YOUR_CURRENT_TUNNEL.trycloudflare.com/api/integrations/safepay/return
SAFEPAY_SANDBOX_CANCEL_URL=https://YOUR_CURRENT_TUNNEL.trycloudflare.com/api/integrations/safepay/cancel
```

Safepay redirects the browser to these public HTTPS paths, which only show
instructions to reopen the original signed-in owner tab; they never update
payment status. In the **sandbox** dashboard choose **Developer → Endpoints/Webhooks
→ Add endpoint**; set its URL to
`https://YOUR_CURRENT_TUNNEL.trycloudflare.com/api/webhooks/safepay` and select
the supported `payment.succeeded` Checkout notification (2.0.0 where available).
When Safepay displays the endpoint's shared webhook secret, save it only in your
private project-root `.env` under `SAFEPAY_SANDBOX_WEBHOOK_SECRET`, change
`SAFEPAY_SANDBOX_ENABLED=true`, then restart the backend. A new quick tunnel
gets a different hostname: update the Safepay endpoint URL **and both**
return/cancel `.env` URLs, confirm the endpoint signing secret still matches,
then restart FastAPI before testing again. Never tunnel
port **8000**, which serves owner sign-in and data. The restricted HTTPS
tunnel has no uptime guarantee. The backend's loopback return/cancel defaults
are useful only if the sandbox permits local redirect URLs; use the HTTPS
proxy callbacks above for this setup.

The Safepay provider has more than one documented webhook version. This
integration currently recognises the modern `payment.succeeded` Checkout
success event with a valid signature and exact stored payment details; old
`payment:created` event variants need a verified real account sample before
support is added. A different payload must leave the order unpaid for review;
do not manually turn an unsigned callback or browser redirect into
`PAID_SAFEPAY_TEST`.

## Test one fictional order

1. Sign in as the real owner at `http://127.0.0.1:5173` and open **Orders**.
   Confirm that **Safepay sandbox (test checkout)** appears in the payment
   selector; it is offered only when the backend has the required local
   configuration. This does not verify Safepay connectivity. Add a fictional
   product with a positive PKR price. Create a **new** owner draft using
   **Safepay sandbox (test checkout)**. Existing `SANDBOX_CARD` orders belong
   to the local simulator and cannot be converted after payment.
2. Confirm the draft; approve owner review if prompted. Click **Prepare Safepay
   test checkout**, then use the **Open Safepay TEST MODE ↗** link to open a
   new tab. The backend sends the order's saved PKR amount to Safepay's
   sandbox and, if the account accepts the request, returns its hosted
   checkout URL. Enter **only**
   [official test-card information](https://safepay-docs.netlify.app/developers/safepay/test-cards/)
   there. Do not enter a real debit/credit card.
3. Return to the original ShopSync AI tab, open **Orders** and refresh. A
   successful browser return may still show `UNPAID` while awaiting the
   webhook. On receipt of a valid signed success message, it becomes
   `PAID_SAFEPAY_TEST`. Check the matching test
   transaction in the Safepay sandbox dashboard. A mismatch, unknown event
   or invalid signature cannot mark an order paid. A `payment.failed` event
   can describe one **retryable** payment attempt on the same tracker; leave
   the order unpaid and review the Safepay sandbox dashboard before retrying
   or cancelling. A stored `SALE` entry is order bookkeeping and not proof
   of a provider transfer.

For an unpaid checkout that appears cancelled or expired in Safepay, use
**Check Safepay status** on the pending order. This owner action fetches the
tracker from Safepay's **sandbox** and checks its tracker, merchant, PKR
currency and original amount. Only a verified terminal cancellation/expiry
lets ShopSync AI close the pending session and cancel the order, restoring
stock. Active or failed payment attempts remain pending (`409`), and a
tracker showing success before its signed success webhook needs manual
review: checking the status **never marks an order paid**. A late signed
success after the order is closed requires manual payment review, never
automatic fulfillment.

Refund approval or cancellation here **does not call Safepay's refund API**;
provider-backed test payments need a separate manual Safepay sandbox refund
and are labelled as requiring manual action. A refund or reversal performed
at Safepay is **not automatically reflected** in ShopSync AI. The backend
rejects direct cancellation while a Safepay checkout is pending; use **Check
Safepay status** and confirm a terminal unpaid state instead. This sandbox
test is not complete live payment or refund support. Keep the local simulator and
provider records clearly separate. Tests use a fake Safepay HTTP response,
synthetic signed webhook and disposable databases; they never send a card
number or make a real Safepay API request:

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
npm --prefix frontend run build
```

If `GET /api/integrations/safepay/status` shows not ready, check only whether
each private `.env` field is present and restart FastAPI. Do not post its
value in a terminal, screenshot or support request. If Safepay reports a
completed test transaction but the order remains `UNPAID`, check whether
your tunnel is still running and whether the **sandbox** endpoint points to
its current hostname. Collect a redacted Safepay event **type and field
names**, plus the backend's HTTP status, to reconcile version differences;
never share a raw payload containing personal details, keys or card data.
