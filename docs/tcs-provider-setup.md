# TCS COD configuration

Implemented against the supplied Cash on Delivery API 1.0.0 OpenAPI file, production origin https://api.tcscourier.com/production/v1/cod.

Private server .env values:

- TCS_CLIENT_KEY: application Client ID, sent as X-IBM-Client-Id (already supplied).
- TCS_USERNAME and TCS_PASSWORD: COD merchant API credentials issued by TCS for your merchant account. These are separate from the developer portal login; request them from your TCS account manager/integration support if not issued.
- TCS_COST_CENTER_CODE: pickup cost center assigned to your merchant account. Obtain the existing code from TCS. The supplied API also supports creating a cost center, but requires merchant credentials, account number, pickup/return addresses; no cost center is invented automatically.
- TCS_ORIGIN_CITY: actual pickup city corresponding to the cost center, for example Karachi only if that is your pickup location.

Subscription is required but does not replace the createOrder required credentials. All four values must be supplied before production booking is enabled. Restart the backend after editing .env.

Owner Orders exposes destination city, actual consignee email, weight and pieces. COD amount comes from the saved order total, reference from the order ID, service O and fragile No. This first integration is for non-fragile COD orders; Safepay sandbox orders cannot create production courier bookings. Confirm the configured overnight service is enabled for your account before booking.

Each booking intent is durably stored with the order. Concurrent/repeated attempts are rejected. Network failures leave SHIPMENT_PENDING and UNCERTAIN; cancellation, shipping and returns remain blocked. Recover a booking only when authenticated COD tracking returns exactly one matching original reference and CN. There is no automatic retry or guessed consignment. If the provider has no matching record, TCS support must resolve the original attempt before any new shipment is created. An explicit cancellation rejection restores BOOKED; an uncertain cancellation stays held. An owner may resolve it after checking the merchant portal, recording whether it remains active or is cancelled and the verification/support reference in the audit history. There is no automatic repeat mutation.

Booking confirmation means BOOKED, not dispatched or delivered. Mark shipped only after physical dispatch. Cancel an unshipped TCS booking first, then cancel the local order. Returned COD tracking details are not delivery proof or scan history.

The provided files cover COD, Ship4Me, SabiAPI2 and Time in Transit. No separate Tracking API OpenAPI was supplied. COD /track-order is used by merchant reference; the separate /production/track/v1 scan-history contract is not guessed.

No real shipment was created during verification. Hosting, domains and public callback provisioning remain outside scope. The Safepay webhook secret is stored privately and sandbox checkout is enabled; provider callback acceptance still needs a reachable signed webhook callback.
