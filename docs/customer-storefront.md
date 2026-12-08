# Customer storefront and owner workspace (local prototype)

The web app now separates three roles by URL: `/` opens the customer
storefront, `/owner` opens owner signup/login and the protected owner workspace,
and `/staff` retains the invited staff portal. An owner session is never sent
to the customer storefront. The storefront and its API operate only on the
local demo backend; publishing a static website does not publish this API.

The owner first creates a real local account and adds products under **Owner
workspace → Orders**. The owner can remove a product from the catalogue there;
its original ID and older order history remain saved. The customer homepage
shows only active products and
their public names, codes, prices, available stock, and any uploaded product
picture or video. Click a product picture to view it at full size. Prices
appear below the picture. See [product media and IDs](product-media.md).
Customers can browse, add in-stock products to their cart, and create a
browser order draft with a contact phone, delivery address, and payment
preference without signing in. They review the saved item prices and total,
then explicitly confirm that draft in their private browser session. The
searchable country-code picker accepts Pakistani
national or international formats (including `0300…` and `+92300…`). The
number is unverified contact information and never identifies a customer's
account. Guest requests and owner replies remain visible only in that
visitor's temporary tab session; another customer cannot recover them by
entering the same phone. **End visitor session** clears private tab data and
revokes the guest token when the backend is available. Visitor history is not
attached to any account after signup.

Product queries and complaints require a customer account. Customer & Commerce
answers grounded catalogue and budget questions in the customer's English,
Urdu, or Roman Urdu when it can; otherwise it asks for owner review. The owner
Inbox shows the exact query and private conversation, while Agent Activity is
accessible only to the owner. A signed-in customer sees only their own
answers; another signed-in account cannot open that conversation.

WhatsApp confirmation is optional, unchecked by default, and requires the
customer's explicit consent, an approved template and the owner's verified
Meta connection. A signed YES linked to the exact template and customer phone
can confirm an order. Without that setup, the customer can confirm the quoted
order in their own browser session; the app never claims WhatsApp delivery.
The fraud score is recorded at confirmation: only a score strictly above the
owner's threshold holds the order for review. A score equal to or below the
threshold books stock and sale atomically. Neither path charges a payment
card. **Your orders** shows each visitor's or signed-in customer's own drafts
and outcomes. They can cancel an unshipped order or discard a pending draft;
WhatsApp draft replacement needs new consent and a new reference. Eligible
returns/refunds require a
reason and wait for owner review. Another visitor cannot look up an order
just by knowing its ID or contact phone. See [UC-4 customer order actions](uc4-customer-order-actions.md)
and [Customer & Commerce setup](customer-commerce-agent.md).

Customer accounts use a password and an opaque temporary token kept in browser
session storage for that tab. Guest visitors use a different opaque short-lived
token in the same tab. Neither another guest nor another account can read that conversation.
The same customer can sign in again later to read their own past messages and
requests, provided MongoDB storage is persistent. Signing out clears the
browser's current customer view; on a shared device, always sign out before
another customer uses it. Pre-existing anonymous visitor chats are not
automatically linked to a new customer account: possession of an email or
phone number does not prove who wrote those older chats. Customer email
ownership is not verified in this local prototype; use fictional account
details for testing. This is not an internet-facing customer login or a
replacement for the signed Meta
WhatsApp webhook. Do not expose the FastAPI owner API via the WhatsApp-only
public tunnel.

Signed-in customers can leave **one editable star rating (1–5) and comment
per active product**. Reviews are public to every visitor, including people
who are not signed in. The page deliberately does not publish a reviewer's
name, account ID, phone or email. Comments themselves are public; do not put
private information in them. Obvious contact details and order IDs are
rejected, but automatic filtering cannot guarantee that prose contains no
private details. A returning customer can see, edit or withdraw their own
review; other customers cannot modify it. Public comments load in pages,
newest updates first, and deleted products no longer show their reviews.
Owner-requested erasure of a registered customer's storefront conversation
also withdraws that account's public reviews.

## Verify locally

1. Start the local MongoDB with `docker compose -p shopsync-ai up -d mongo`,
   set `MONGODB_URI=mongodb://localhost:27017` in the backend `.env`, then
   restart FastAPI. Customer account signup and login need this persistent
   database. Open
   `http://127.0.0.1:5173/`. It should show the customer storefront rather
   than the owner login. Open `/owner` separately and sign in as the owner.
2. Add or check an active product with a picture under owner **Orders**, then
   refresh `/`. Its picture should stay inside its card; the name and price
   should sit below it. Click the picture to open and close a larger view.
   The storefront should show its saved price and stock. Out-of-stock items
   must be identified and unavailable for an order request.
3. Signed out, add an available product to the cart and try an invalid phone
   and an empty address separately; each must show a field-specific error.
   Enter a real-format country code and a fictional phone/address, then save
   the order draft. Check its itemized quote in **Your orders** and explicitly
   confirm it. With no approved template, this is a browser confirmation: an
   order at or below the owner risk threshold confirms automatically, while a
   score above it waits for owner approval. The owner can read the order; no
   WhatsApp send is claimed. A stock-zero product shows disabled **Out of stock**.
4. Sign up as Customer A and ask about a product under PKR 1000. The agent
   should offer only available matching products, using the language of the
   question. In owner Inbox, the exact text should appear without a reply
   badge if the agent answered. File a complaint to trigger owner review and
   reply from owner Inbox. Check that A sees the owner's reply in the private
   customer thread. The owner can also use **Review as owner** on an
   agent-answered conversation, reply, then **Resume agent**; the customer
   thread shows these changes after its next refresh. Sign out, sign in as
   Customer B, and confirm A's private conversation is absent. Sign back in
   as A to recover A's replies.
   Guests cannot submit queries or complaints without signing in.
5. As Customer A, rate an active product and add a fictional comment. Sign out
   and confirm Customer B sees the same public stars and comment without
   seeing Customer A's private account or messages. Sign back in as A to edit
   or withdraw the same review; the public count should update accordingly.
6. Remove a product in owner **Orders**. It should disappear from the owner
   active-product list and customer catalogue, and its media and reviews
   should stop being publicly accessible. Older saved orders should still show
   their original item and price.

The storefront has no production checkout: Safepay TEST MODE and local test
cards remain in the separate owner Orders workflow until verified customer
identity and a secure customer payment flow are implemented. Likewise, live
Meta delivery and customer handset timing require the separate WhatsApp
Business Account setup.
