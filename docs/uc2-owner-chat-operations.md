# Owner chat: orders, inventory and customer replies

In the authenticated **Owner chat**, the orchestrator reads the saved UC-4
ledger and the owner's customer inbox. The separate **Orders** and **Customer
inbox** tabs remain available for manual work. The customer never sees owner
agent activity or another customer's private thread.

Try these examples from the owner account after creating a few local orders
and customer messages:

```text
Mujhe dikhayo kitne orders aaye hain
Show orders waiting for my approval
Approve order 0123456789ABCDEF
Reject order 0123456789ABCDEF
Show customer complaints
Show customer queries
Reply to customer 0123456789ABCDEF0123456789ABCDEF: We will check your parcel today.
Add 5 units to product 0123456789ABCDEF0123456789ABCDEF
Product 0123456789ABCDEF0123456789ABCDEF mein 5 stock add karo
Show agent status
Enable Customer & Commerce agent
Disable Supply Chain & Operations agent
Customer & Commerce agent enable karo
```

Replace each example ID with the exact order or customer conversation ID the
chat displayed. An order count includes drafts, confirmed orders and risk
holds; the response breaks out statuses and shows the current pending risk
IDs. Only a `RISK_HOLD` with a real pending fraud approval can be approved or
rejected. The owner can also say **isko approve karo** or **isko reject karo**
immediately after a response showing exactly one pending risk order in that
same chat. This shorthand uses a saved order ID from the UC-4 ledger, never
an ID extracted from a customer's message or generated prose. When the target
is unclear, the chat asks for the exact ID and
does not change any order. Approval rechecks stock and the saved order quote;
its SQLite transaction books stock and sale once. An order at or below the
configured fraud threshold was already confirmed without a routine owner
decision. Returns and refunds keep their separate owner approval workflow.

For inventory, copy the **existing product ID** from the owner **Orders**
product list. `Add 5 units to product <ID>` (or the Roman Urdu form above)
increases that product's stock by five; it does not create another product or
change the ID. Use one exact 16- or 32-character hexadecimal product ID and a
whole-number quantity from 1 to 1000. Only the signed-in real owner can issue
the command. The owner chat records the previous and updated quantity and
uses a replay-safe action key so retrying the same request cannot restock twice.
Check the new stock in **Orders** or the customer catalogue after the reply.

To publish a **new** product from Owner Chat, click **Add product with photo**.
Enter its name, explicit PKR price and starting stock, and select a JPEG, PNG
or WebP image up to 5 MB. The form will not publish a name and photo alone:
the price and starting stock are required. The action creates a new unique
product ID and stores its image before the product appears in the customer
catalogue; refresh the customer storefront to see it. Existing products keep
their original IDs. Media is local-only in the current demo configuration.
The owner chat reply displays the new ID and photo. A lost response keeps the
same request reference for a safe retry: reselect the identical image after a
page reload, check the catalogue, then retry the same name, price and stock.
The image bytes are not written into the chat history or browser session
storage. A new submission with a new request ID creates a different product.

`Show agent status` reports the two active specialist handlers currently
available. Use an exact `Enable Customer & Commerce agent` or `Disable Supply
Chain & Operations agent` command to change these owner settings; Roman Urdu
`Customer & Commerce agent enable karo` also works. The Settings screen shows
the same saved switches and audit trail. The other proposed specialist roles
are not installed yet; chat will not claim to have enabled them. Disabling
both specialist handlers prevents new read-only routed answers, but the
owner can still turn an available handler back on through chat or Settings.

Complaint and query results include the customer's saved original message
and a conversation ID. A reply goes through the same owner-scoped service as
the manual Inbox. Web customers read it in their private conversation; a
WhatsApp reply is queued only when the verified connection and customer
service window allow it. **Queued or accepted is not delivered**: check the
customer Inbox for the signed delivery receipt or a delivery-attention notice.
The chat does not accept a phone number or customer name as proof of which
conversation to answer.

Read-only agent requests still use the LangGraph owner orchestration. An
explicit business command executes at the authenticated API boundary after
the owner supplies a precise decision, so replaying a saved graph checkpoint
cannot repeat a sale or customer message. The request and response are saved
in the same owner chat history and audit; business commands do not claim to
be a completed LangGraph node.

From the repository root in PowerShell, verify the owner and customer flows:

```powershell
python -m pytest -q backend/tests
npm --prefix frontend run build
```

These automated tests use local storage and stubbed external providers; a
real WhatsApp customer reply requires a connected account, valid signed
webhook and a current customer-service window.
