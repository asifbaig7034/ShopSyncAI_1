# UC-3 / UC-4 integration checkpoint

The `integration/uc3-uc4` branch already contains the independently developed
UC-3 and UC-4 applications. Their own folders do not register routes in the
root application. This checkpoint connects the **root** FastAPI and Vite apps,
the UC-1 owner session, and one owner workspace.

## Teammate UC-4 branch in the root dashboard

After merging the teammate's `uc4` branch, the folder
`ShopSyncAI_UC4_Orders/shopsync-uc4/` contains a **separate** MongoDB-backed
FastAPI/static-JavaScript prototype. The root app still runs from
`backend.app.main:app` and `frontend/`. Opening that nested folder in VS Code
does not register its pages or API in the main app. The root **Orders** page
shows the working UC-4 order/product actions already integrated with UC-1,
UC-2 and UC-3, plus the teammate's missing overview concepts:

- Orders, risk holds and open returns, booked net sales from root `/api/finance`;
  order activity from root `/api/audit`. Amounts and events come from the same
  SQLite order ledger, including provider-backed *test* payment bookkeeping.
- Owner-only read access to root `/api/notifications` for local UC-4 order
  notice **statuses**. The response omits phone numbers and message text.
  Notices from a signed WhatsApp customer are now linked to the verified
  owner, number and conversation and handed to the durable UC-3 Mongo sender.
  Simulator and owner-entered-phone notices have no signed link and stay local.
  Sending also requires an open 24-hour customer reply window; delivery
  receipts and failures appear in **Inbox**.
- Draft source-key retries now compare the original request snapshot even
  after the order has been edited or confirmed. New orders store that snapshot
  in-place; existing orders retain their legacy replay behavior. The original
  request is not exposed in the order API. The customer storefront preserves
  the exact pending request across a same-account reload, so a failed response
  can be retried without making a second owner request.
- Editing the first line of an owner order draft keeps its other product lines.

The standalone branch has a different authentication token, MongoDB document
IDs, unscoped collection names, transaction/lease worker and WhatsApp sender.
Replacing the root orders router or SQLite service with those files would
disconnect existing owner sessions, UC-2 events, UC-3 customer order status,
product media, Safepay test payments and current order data. Its
`scripts/migrate_sqlite.py` imports the *old standalone* schema; it does not
carry all root data (media, payment sessions or agent events). Do **not** run
that script on `SHOPSYNC_DB`, point its `MONGODB_DB` at the root UC-2/UC-3
collections, or launch its sender alongside the root app. Converting the root
ledger to MongoDB needs a separate migration with a data audit and rollback
plan. The merged nested app remains available as the branch's testable source.

To check the integrated frontend, sign in at `/owner`, open **Orders**, add a
product and confirm a test COD order. The order count and booked net sales
should update, and **Order activity** should show an audit entry. If the order
needs risk approval, approve it first. Owner-created orders do not queue a
WhatsApp notification, so an empty UC-4 message queue is expected. Open the
customer storefront in the same browser tab, select a product and send an
order *request* as a guest or signed-in customer; the owner receives it in
**Inbox**. A signed WhatsApp YES can confirm an eligible low-risk order only
after explicit opt-in and an approved template; without Meta setup it remains
pending, and high-risk decisions need owner review. During an uncertain
network result, **Retry saved request** reuses
the original details and reference after a same-tab page reload. It does
not confirm an order or take a payment.

## Local demo flow

1. Start your existing MongoDB, or use the disposable local demo DB. Keep
   your private `.env`; optionally set `SHOPSYNC_DB` to a persistent SQLite
   path. The default is `data/shopsync-orders.sqlite3` relative to the root.
2. Start the backend from the repository root with
   `..\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload`.
   Start the root frontend from `frontend/` with `npm run dev`.
3. Sign in as the real UC-1 owner. Open **Orders** to add a product and create
   an order; open **Inbox** to simulate a fictional customer message. A
   customer does not receive an owner session.
4. Try an order command using the same phone in the Inbox. UC-4 owns order
   rules and stock; UC-3 stores the conversation and handles owner handover.
   Repeating a message ID must not create a second order.
5. Ask the UC-2 owner assistant about products or recent orders. The real
   owner reads the order ledger while the synthetic UC-2 verification owner
   retains its separate fixture data.

`/api/products`, `/api/orders`, `/api/returns`, `/api/conversations` and
`/api/demo/messages` share the root backend address. Owner endpoints require
the UC-1 real owner session. The customer simulator also requires that owner
session **from the owner's browser**, but stores distinct customer identities;
customers cannot call owner-only endpoints.

## Deliberate integration limits

- UC-4 retains its tested SQLite transaction engine for the order/product
  ledger. UC-1/UC-2 and the UC-3 inbox use MongoDB or an explicitly disposable
  local demo store. The SRS requirement for one shared data layer is **not yet
  met**. Back up SQLite and MongoDB. Moving orders to MongoDB later requires
  a transaction-capable replica set and a data migration. Do not run the
  separate UC-4 server against the same SQLite file as the root app.
- UC-1 WhatsApp read verification does not provide message sending/webhook
  authorization. UC-3 now supports a signed webhook and durable outgoing
  queue, but they stay disabled unless the owner configures a real Meta app,
  sending permission, persistent MongoDB and public HTTPS callback. See
  [live setup](uc3-live-whatsapp.md). Use the signed-in customer storefront for
  fictional web requests until your own Meta test number is connected; the
  offline simulator is still available through its owner-only API for tests.
  Signed live `ORDER`, `EDIT`, `CONFIRM`, `CANCEL`, `RETURN`, and `REFUND`
  commands use the shared order ledger with verified sender ownership and
  replay protection. Unclear purchase requests ask for details before
  creating a draft; high-risk orders and refunds require owner review.
- UC-4's original test harness uses a separate bearer token; integrated
  routes use UC-1 sessions instead. UC-3's original OpenAI setting is not
  copied into the root app, which retains UC-2's local Ollama option. Local
  customer replies use deterministic intent, owner-saved delivery terms and
  catalogue facts for English, Urdu and Roman Urdu with owner handover when
  uncertain. An optional local Ollama classifier sees only allowlisted generic
  intent and language words on safe questions; it never generates prices, order
  facts or customer-facing answers. Signed WhatsApp `STATUS <order-id>` reads
  only the sender's own UC-4 order. Only explicitly verified UC-4 orders can
  bridge notices from SQLite to the root Mongo sender; outside its reply
  window a notice expires with owner attention instead of claiming delivery.
- UC-2 reads the UC-4 product/order ledger and coordinates committed UC-4
  order and stock changes via its outbox. Synthetic event checks remain
  separate from those real order events.
- This is a single-brand local prototype. Approvals in the local simulator
  do not charge customers or send external messages. Run the local demo with
  one backend worker; customer-command processing and owner handover use a
  per-process conversation lock, not a distributed queue.

## Verification

From the repository root in PowerShell (the Python environment for the
existing project lives in the parent directory):

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
```

Then from `frontend/`:

```powershell
npm run build
```

After both pass, inspect the owner screens, simulated conversation/order flow,
and the known two-store limit before publishing changes.
