# UC-4: free local payment test mode

This project includes a **local simulation** for fictional PKR orders. It is
not a bank, card processor, Safepay, JazzCash or a gateway integration. It
never requests a card number, contacts a payment provider, captures money or
issues a real refund. No gateway account, API key, public tunnel or payment
fees are needed for this local test.

## Try the local payment flow

With `DEMO_MODE=true`, MongoDB and FastAPI running on loopback, sign in to the
real owner account at `http://127.0.0.1:5173`. In **Orders**, add a fictional
product with a positive PKR price, create a draft with **Local test card (no
real money)**, and confirm the order. If your owner settings require review,
approve that order first. On the confirmed order choose **Simulate declined**
to verify that it remains `UNPAID`, or **Simulate paid** to set the separate
`payment_status` to `PAID_SANDBOX`. Use fictional customer details. The
simulation never asks for card details and a successful test does not mean
anyone actually paid. The local test order cannot be marked shipped until a
successful simulated payment is recorded.

The simulation is available only to an authenticated real owner when
`DEMO_MODE=true`; run the demo backend on loopback. Staff sessions, the customer chat
simulator and signed WhatsApp customer conversations cannot initiate this
payment. Existing `COD` and `BANK_TRANSFER` order methods are unchanged.
An attempt uses a one-time `attempt_key` bound to its order: sending the same
outcome/key again returns the original result; reusing that key with a
different outcome returns a conflict. Successful payment is saved in the
SQLite order ledger; a decline leaves it unpaid. Cancellation or an approved
return/refund of a successful **test** payment records `REFUNDED_SANDBOX`,
which means only that the simulated bookkeeping was reversed. The original
UC-4 `SALE`, `CANCELLATION` and `REFUND` ledger entries are bookkeeping and
are not proof of external settlement. Cancelling an order closes any pending
return/refund request and does not book a second reversal after a completed
refund; a completed return does not restore stock a second time.

From the repository root run local validation:

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
npm --prefix frontend run build
```

## Separate official provider sandbox

If the project must demonstrate an **external payment provider**, Safepay's
[official Pakistan sandbox information](https://safepay.helpscoutdocs.com/article/5-what-is-safepay)
says sandbox integration is free and only supports test transactions. Create
an account via [Safepay's dedicated sandbox site](https://sandbox.api.getsafepay.com/),
verify your email and obtain sandbox API credentials
inside its dashboard. Keep the secret key in a private server-side `.env`;
never put it in React, Git, screenshots or chat. A real Safepay test checkout
is implemented separately from this simulator: follow
[Safepay sandbox test checkout setup](uc4-safepay-sandbox.md) for the private
keys and signed webhook callback. A browser redirect alone must not mark an
order paid. Do not enter live credentials or a real bank/card number in this
local simulation.

Production onboarding and transaction pricing are separate from the free
sandbox. Nothing in the local simulator enables an external test or live
payment; the Safepay test checkout is a distinct, opt-in flow.
