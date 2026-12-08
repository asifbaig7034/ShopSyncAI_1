# UC-4: customer order actions and owner review

The root ShopSync AI app uses its SQLite order ledger for product, stock, risk,
sales and return decisions. Meta webhooks are accepted only with the configured
signature and business number; a customer phone typed into the website never
authorizes a WhatsApp action. Set up a persistent MongoDB, a verified WhatsApp
connection and signed webhook before trying the **live** commands below.

## Live WhatsApp flow

Send these commands from the customer's WhatsApp number to the connected
business number. Replace the example SKU/address and use the generated order
ID returned in the draft summary:

```text
ORDER BAG-001 1 | House 10, Lahore | COD
EDIT ORDER_ID BAG-001 2 | House 10, Lahore | BANK_TRANSFER
CONFIRM ORDER_ID
STATUS ORDER_ID
CANCEL ORDER_ID
RETURN ORDER_ID The item arrived damaged
REFUND ORDER_ID Wrong size
```

`ORDER` only creates a draft. Its answer includes the items, quantity, price,
address, payment choice and total; stock and sales are unchanged until the
customer sends the exact `CONFIRM ORDER_ID`. A malformed or ambiguous request
asks for details and may show available products instead of creating an order.
The signed sender must own the order. Replaying a Meta message ID cannot book
another sale. Only a fraud score **greater than** the configured threshold
holds a new order for the owner; a score equal to the threshold confirms
after customer confirmation. Low-risk confirmation books stock and sale
in one SQLite transaction. Returns and refunds always await an owner decision.

Owner notifications for signed WhatsApp orders travel through the existing
durable Mongo WhatsApp sender. The sender checks the original owner, number,
recipient, credential fingerprint and current 24-hour reply window. It retries
definite pre-send connection errors and rate limits. An ambiguous send outcome
or an accepted message whose signed delivery receipt later reports failure
needs owner follow-up; it is not resent blindly because that could send a
duplicate. Outside the allowed reply window, the owner is alerted instead of
sending an unauthorized free-form message.

## Customer storefront and owner dashboard

With the **local storefront demo** enabled, visitors can submit a cart with
contact number, address and payment preference without signing in. When an
approved Meta order template, verified connection and explicit customer opt-in
are available, the website creates an order draft and asks for a signed YES/NO
on WhatsApp. The template now shows payment choice alongside the address in
its existing fourth variable. If the customer has not opted in or Meta is
unavailable, the website instead creates an order draft for explicit
confirmation in that customer's private browser session. A WhatsApp opt-in
submitted to an ineligible number may be saved as an Inbox contact inquiry;
the page identifies that inquiry as not an order and lets the customer start
browser checkout. Browser confirmation does not claim WhatsApp delivery.

In **Your orders**, a guest session sees only its own orders; a signed-in
customer can recover its own history after logging in again. Eligible
unshipped orders can be cancelled, and eligible confirmed/shipped orders can
submit a reasoned return or refund request. A browser draft can be discarded;
its saved quote is immutable, so changes require a new draft. A WhatsApp draft
may be discarded or replaced; replacement cancels the old reference and
requires **new opt-in** and a new WhatsApp confirmation. An old template's YES cannot confirm the
replacement. Owner decisions appear in the original customer's private web
thread. When the same customer has also sent the signed YES and the 24-hour
window is open, the system queues a WhatsApp update as well.

The owner can set fraud threshold and return window (1–90 days, default 14)
in Settings. Delivery options remain owner-authored descriptive text; they are
not a priced checkout shipping-method selector. A refund updates the local
financial ledger and records any manual payment-provider obligation. It does
not issue a real provider refund or claim that external funds moved.

## Validation from the repository root (PowerShell)

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests\test_uc04_orders.py backend\tests\test_uc04_customer_storefront_orders.py backend\tests\test_uc04_whatsapp_confirmation.py backend\tests\test_uc04_order_notice_delivery.py backend\tests\test_uc03_live_sender.py backend\tests\test_uc03_live_webhook.py backend\tests\test_uc01_policies.py
..\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\test_uc04_browser_checkout.py backend\\tests\\test_uc04_threshold_customer_channels.py
npm --prefix frontend run build
```

For a live check, use your approved Meta template and connected business
number, send `ORDER`, read the full summary, then send `CONFIRM`. Check the
owner Orders page, customer Inbox and signed WhatsApp delivery receipt. Do not
infer successful delivery from a provider API acceptance alone.
