# UC-3: live WhatsApp setup and limits

The root ShopSync AI backend has a single-brand WhatsApp integration. Live
messaging is **off by default**. The local customer simulator keeps its own
conversations and never sends to Meta. Conversations link to a minimal,
owner-scoped customer profile by an opaque ID without copying the phone number
into a second record. With live mode enabled, signed Meta
messages addressed to the saved number enter the owner Inbox; bot responses
and owner takeover replies are queued in MongoDB and submitted by the backend
worker. A Meta send response means **accepted**, not delivered; signed message
status callbacks are used to show sent/delivered/read/failed.

## Setup on your own Meta test number

1. In the project root, configure a **persistent** `MONGODB_URI` and keep the
   existing `INTEGRATION_ENCRYPTION_KEY` private and unchanged. Run the backend
   with exactly one Uvicorn worker. Do not use the disposable in-memory demo DB
   for live messaging; startup rejects that configuration.
2. In the owner Settings screen, connect the actual WhatsApp Business Account
   ID (WABA ID), registered business phone-number ID and Meta access token.
   This first check proves only that the token can read the phone-number list.
   The app also needs `whatsapp_business_messaging` permission to send and
   receive messages. Select the correct Meta app and WABA subscription.
3. Set these **server-only** values in your existing private `.env`:

   ```dotenv
   WHATSAPP_LIVE_ENABLED=true
   WHATSAPP_VERIFY_TOKEN=your-private-random-value-at-least-16-characters
   WHATSAPP_APP_SECRET=your-actual-meta-app-secret
   ```

   The verify token is a secret value **you choose** and enter again in the
   Meta Dashboard. The app secret comes from your actual Meta app; it is not
   the WhatsApp access token. Never put either in the React frontend or Git.
   Restart FastAPI after changing the `.env` file.
4. Expose **only** `/api/webhooks/whatsapp` through a public HTTPS endpoint with
   a valid certificate. Keep the owner account/API and MongoDB private and
   protect your reverse-proxy trust boundaries. In the Meta Dashboard set
   the callback URL to `https://YOUR_DOMAIN/api/webhooks/whatsapp`, enter the
   same verify token and subscribe the WABA to the `messages` field. `localhost`
   and self-signed certificates cannot receive Meta webhooks.
5. Check the local prerequisite hints in Settings. These do not test Meta's
   public webhook subscription or guarantee successful delivery. Save verified
   delivery options in the Business profile if you want the assistant to
   answer general shipping questions; otherwise it asks the owner.
6. From a number allowed by your Meta test configuration, send a new WhatsApp
   message to the connected business number. In **Customer inbox**, the
   message should appear under a `WhatsApp` conversation. A known product
   question can receive a data-backed reply; complaints and uncertain requests
   switch to owner handover. Take over and reply from the owner Inbox. Check
   the status shown for the queued, accepted or delivered message. Send a
   complaint to see owner handover and read-only complaint routing in the
   inbox. An existing numeric-phone customer can use `STATUS <order-id>` for
   their own UC-4 order status. For fictional browser tests, sign in on the
   customer storefront and send a message from that account instead. Offline
   scripted simulator API tests remain separate from live WhatsApp delivery.

Meta's free-form text messages are allowed only within 24 hours after the
customer last messaged the business. The sender checks this window again at
delivery time and does not send after it closes. No template sending or
business-initiated messaging is implemented. The backend does not assume
permission merely because UC-1 read verification succeeded: missing or
rejected sending permission appears as a failed/blocked message in the inbox.
Network timeouts after sending and interrupted delivery attempts can have an
unknown outcome; those jobs need owner review instead of an automatic repeat.

Currently the live channel answers greetings, known product questions,
in-stock suggestions and availability from the UC-4 product catalogue,
plus general delivery questions from owner-saved delivery options. A
complaint is handed to the owner and sent as a privacy-limited read-only
notification to a relevant enabled agent. A signed customer with a numeric
sender can read only their own order using `STATUS <16-hex-digit ID>`;
live `ORDER`, `EDIT`, exact `CONFIRM`, `CANCEL`, `RETURN` and `REFUND` commands
now use the shared UC-4 ledger through that verified sender. A new order
starts as a draft and includes a full quote before the customer confirms it;
high-risk orders and return/refund requests wait for the owner's decision.
Unsupported media/interactive messages are recorded for handover, without
pretending to have parsed the attachment. Customer-facing replies are rule-
based English, Urdu and Roman Urdu. Optional customer-side Ollama intent and
language classification receives only generic allowlisted words for safe
shopping questions; it never sees a phone, address, order ID or a full raw
message and does not generate customer-facing answers. Directly identifiable
or unsafe messages use deterministic intent/language handling or owner
handover. UC-2's Ollama still
classifies **owner** requests separately. This is a single-owner prototype and does not yet
provide an external-grade multi-worker messaging deployment.

## Local verification (no live customer messages)

After applying the UC-3 patch and installing the project dependencies, run
these commands from the repository root in separate PowerShell steps:

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
```

```powershell
npm --prefix frontend run build
```

The automated tests sign synthetic webhook requests and mock Meta Graph API
responses; they never send a customer message. Passing them confirms the
local contract, **not** a working Meta account or public callback. A real
end-to-end check requires your Meta credentials, number, permitted test
recipient and public HTTPS callback, followed by the five-step setup above.

## UC-3 acceptance still requiring live verification

The Meta Dashboard's own **test webhook** list is not evidence that ShopSync's
callback receives notifications. Configure the public callback above, then
send a new message from an allowed test phone. Verify the matching WhatsApp
conversation in the ShopSync Inbox, an owner reply, and a Meta **delivered**
receipt. An accepted Graph API response alone does not establish delivery.
Repeat this check in English, Urdu, and Roman Urdu, and check both complaint
handover and a product answer against a saved price and current stock.

For a timestamped live reply probe, open an **existing** WhatsApp thread in
the owner Inbox, set it to Bot (if it was taken over), and copy its opaque
32-character conversation ID. With your backend running locally and that
same real owner signed in, run from the repository root:

```powershell
python -m backend.scripts.measure_uc3_reply --owner-email you@example.com --conversation-id YOUR_32_CHARACTER_THREAD_ID
```

The script asks for the owner's password without displaying it and sends it
only to the local API; alternatively, set `UC3_OWNER_TOKEN` in the private
shell environment. It disables HTTP proxies and redirects, refuses remote
base URLs, and prints no customer text, phone number or token. **After** it
prints "Send a NEW simple WhatsApp message", ask a permitted customer handset
to send `Hi` or a known saved-product question. It waits for a *new* signed
inbound message and its paired automatic reply with a signed Meta
`delivered`/`read` receipt. Only a valid receipt interval of 10 seconds or
less passes. An API `accepted` response, an owner handover, an uncertain or
failed send, or missing trustworthy timestamps cannot pass. The default
90-second observation window lets a real receipt arrive; it does **not**
change the 10-second answer target. Repeat with an English, Urdu and Roman
Urdu question and record the measured values and failed cases. Use only an
owner-scoped real WhatsApp thread; local simulator messages cannot pass.

The recorded interval is from Meta's signed inbound timestamp to the signed
delivered receipt timestamp. That is useful server-side evidence but still
does not prove the message appeared on the customer's handset at that moment.
Provider timestamps may have only second-level precision, so a result close
to 10 seconds is approximate. Repeat the measurement and confirm on the
customer's handset.
For the final SRS acceptance check, also time actual receipt on the handset
and record the device/network conditions.

The SRS asks for at least 85% correct customer-intent classification on a
test set and a reply to simple messages within 10 seconds. Neither follows
from mocked HTTP tests. Use a separate, reviewed set of fictional prompts
across all three languages; record expected intent, actual response or owner
handover, and the percentage correct. For live timing, measure from sending a
simple question on the customer's handset until its reply appears there, across
multiple attempts. Keep the result and the test conditions in the FYP report.
The local 30-prompt language/intent probe and 50-conversation isolation check
are described in [offline acceptance](uc3-offline-acceptance.md). They do not
substitute for the handset timing or delivered-receipt checks.
If either target fails, leave it open rather than counting a synthetic reply
or an API `accepted` status as a pass. The optional Ollama classifier receives
only allowlisted non-identifying words; it is unavailable when local Ollama is
not configured, and blocked messages use deterministic classification or
owner handover. This privacy boundary means LLM interpretation is not claimed
for every inbound request.

Live UC-4 commands require the signed customer's numeric sender and an order
linked to that phone. Repeated webhook IDs cannot book another sale. Notices
from a verified customer use the existing durable UC-3 sender only during the
allowed 24-hour reply window; an expired or uncertain notice needs owner
follow-up. See [UC-4 customer order actions](uc4-customer-order-actions.md).

## Customer-data removal in the owner Inbox

The real owner can open a customer thread in **Customer inbox** and choose
**Erase local customer data**. After confirmation, the app removes this
customer's local UC-3 conversation, profile, complaint cases and related
outbox/event records. A queued or in-flight WhatsApp reply blocks erasure
until its outcome is known. If delivery is uncertain, the owner must review
that warning and confirm the uncertain outcome separately. A 14-day opaque
message-ID marker prevents a delayed replay of an erased inbound message from
recreating the chat; a genuinely new message can start a fresh thread.

This action cannot unsend WhatsApp messages already received by a customer,
remove data held by Meta, or delete UC-4 orders and payment records. Any
separate business-accounting or provider deletion request needs its own
review. Do not erase a conversation merely to hide an unresolved delivery
status or customer complaint.
