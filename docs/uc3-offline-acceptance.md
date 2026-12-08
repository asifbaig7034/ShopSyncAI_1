# UC-3 offline acceptance checks

The tests in `backend/tests/test_uc03_acceptance.py` use one fictional shop,
two saved products, owner-authored delivery terms, and no Meta credentials.
They exercise the integrated owner-only customer simulator with 30 separately
worded questions: 10 English, 10 Roman Urdu and 10 Urdu. The expected result
for each question is a visible kind of answer or owner handover, its language,
and, for a complaint, the stored routing category. The test reports the
number correct and requires **at least 85%** on this fixed offline set. It
checks the product catalogue and shipping policy supplied by the test owner;
it never treats an invented price or delivery estimate as correct.

The second test starts **50 simultaneous, independent fictional customer
conversations** at the local service boundary. It checks that every customer
gets a distinct conversation, an isolated profile and one response. This
probes concurrency safety; it does **not** measure server capacity, network
latency or live WhatsApp throughput. Run both from the project root on the
Windows machine with the existing installed project dependencies:

```powershell
..\.venv\Scripts\python.exe -m pytest -q -s backend\tests\test_uc03_acceptance.py
```

On success, run the complete backend suite and the frontend build as usual:

```powershell
..\.venv\Scripts\python.exe -m pytest -q backend\tests
npm --prefix frontend run build
```

Record the printed offline score and any failed cases in the project report.
The prompts are fictional and can be extended with fresh, independently
reviewed wording; do not replace them after looking at failures merely to
raise the score. If the score falls below 85%, fix the behavior and recheck
the previously failing phrases as well as a fresh review set.

The SRS **simple customer response within 10 seconds** needs a separate
end-to-end measurement: send a plain message from a permitted customer's
handset, time until its answer appears on that handset, and repeat under
stated conditions. A local simulator response or Graph API `accepted` status
does not prove this target or message delivery. Similarly, passing these
offline checks does not prove Meta app publishing, phone registration,
webhook subscription, sending permission or a signed `delivered` receipt.
Keep these external acceptance items open until the real WhatsApp Business
Account is configured and tested.

For a real configured WhatsApp thread, the owner can run
`python -m backend.scripts.measure_uc3_reply --owner-email you@example.com --conversation-id YOUR_THREAD_ID`
from the repository root, then send a **new** simple customer WhatsApp message
after the script prompts. It requires a signed inbound plus a matching signed
delivered/read receipt and checks their saved interval against 10 seconds;
it cannot pass on `accepted` alone. This server-observed metric supports, but
does not replace, the separate customer-handset timing above. See
[live WhatsApp setup](uc3-live-whatsapp.md) for its prerequisites and limits.

These checks relate to the UC-3 use-case and the nonfunctional requirements
on concurrency, privacy and response timing in the updated SRS. The older
standalone UC-3 document's FR-06–FR-08 labels refer to a different numbering
scheme and should not be used as current SRS identifiers.
