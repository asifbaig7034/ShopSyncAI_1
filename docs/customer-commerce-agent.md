# Customer & Commerce agent: local verification

The customer storefront at `/` separates shopping from support. Anyone can
browse and add in-stock products to the cart. A visitor can submit a product
request with an international contact number and delivery address without
creating an account. Asking a product question or reporting a complaint
requires a signed-in customer account. Account tokens scope the customer's
private questions and answers; an entered contact number never grants access
to another customer's history. The owner can read the exact incoming text in
**Customer inbox**. Agent Activity is available only in the owner workspace
and does not repeat customer message contents.

The Customer & Commerce agent reads the owner's current catalogue to answer
product, price and stock questions and to suggest in-stock items within a
stated PKR budget. It uses the customer's detected English, Urdu or Roman Urdu
for the reply. A local Ollama model may classify privacy-filtered shopping
intent when configured; product facts and reply text come from saved data,
not from model-generated prices or stock. Complaints, explicit requests for
a person, unavailable facts and uncertain questions go to the owner for a
reply. An ordinary question answered by the agent does not require owner
approval. The owner can review it without interrupting the agent.

In **Owner workspace → Customer inbox**, the owner can inspect the exact
customer question, explicitly take over a web conversation, send a private
reply, and resume the agent once the customer has received an answer. The
customer storefront refreshes its own session-scoped conversation and shows
owner replies and review status there. A guest can see these web updates
while the original visitor session remains valid; a returning signed-in
customer sees them after signing in again. Owner-only Agent Activity stays
outside the customer screen. A web reply does not itself send WhatsApp.

For an order request, WhatsApp confirmation is optional and **off by
default**. The checkbox names the shop and asks permission specifically to
send an order confirmation via WhatsApp. A customer-supplied phone alone does
not establish permission or authenticate a WhatsApp reply. Live initiation
requires all of the following:

1. A connected and verified WhatsApp Business phone number, durable MongoDB,
   `WHATSAPP_LIVE_ENABLED=true`, and configured app secret/verify token.
2. An approved utility template whose BODY displays four placeholders:
   `{{1}}` = order reference, `{{2}}` = exact product names and quantities,
   `{{3}}` = quoted total in PKR, and `{{4}}` = delivery address. The recipient
   must see the material details before choosing Yes or No. Configure two
   quick-reply buttons (Yes at index 0, No at index 1). Set
   `WHATSAPP_ORDER_TEMPLATE_NAME` to its approved name and
   `WHATSAPP_ORDER_TEMPLATE_LANGUAGE` to its approved locale (default
   `en_US`). Configure the template in WhatsApp Manager first.
3. The customer explicitly checks the storefront WhatsApp permission box.

The website saves an unconfirmed UC-4 draft and queues that approved template.
An API acceptance ID is **not proof of delivery**. Only a signed inbound
response linked to the exact template message, business number, recipient and
order ID can confirm or decline the draft. Confirmation checks current price,
stock and fraud rules: orders whose fraud score is at or below the configured
threshold book stock and the sale atomically; only scores above that threshold
pause for owner approval.
When Meta or template configuration is absent, the customer may instead
explicitly confirm the saved quote from the original private browser session.
The same risk threshold and atomic stock booking apply; that browser flow
neither sends WhatsApp nor proves ownership of the entered phone number.
Price changes, unavailable stock, failed/uncertain sends, and an absent Meta
configuration do not silently confirm an order. No website order request
initiates a card payment. A plain unlinked `YES` never confirms an order.

To check the local flow, start MongoDB, FastAPI and Vite as usual, create a
real owner under `/owner`, enable the Customer & Commerce agent, and add
fictional products of different prices. At `/`, try a guest cart/order request
and enter a phone such as `0300 1234567` with Pakistan `+92`; an empty address
must display its own error. Sign in as Customer A to ask about a product under
PKR 1000 in English, Urdu or Roman Urdu. Confirm that only matching, in-stock
products appear, no owner-approval banner appears for a grounded answer, and
the owner sees the exact question. Report a complaint and check that it asks
the owner to reply. Sign in as Customer B and confirm Customer A's conversation
is absent. With no approved Meta template, confirm the UI never claims to
have sent WhatsApp or confirmed an order.

From the repository root, run:

```powershell
python -m pytest -q backend/tests
node --test frontend/src/features/storefront/phoneCountry.test.mjs
npm --prefix frontend run build
```

Use synthetic phone numbers and Meta's authorized test setup during local
testing. Never put Meta access tokens or app secrets in the React build.
