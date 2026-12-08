# Run the four use cases locally

From the project folder, run `./Start-ShopSync.ps1` in PowerShell.

- Customer shop: http://127.0.0.1:5173/
- Owner account and workspace: http://127.0.0.1:5173/owner
- Limited staff portal: http://127.0.0.1:5173/staff
- Local recovery email inbox: http://127.0.0.1:8025/

Create your own owner account. No preset password is required. The launcher
preserves private configuration and database records across restarts.

MongoDB is the durable shared store. Commerce transactions retain the existing
SQL validation rules through an in-memory projection; no SQLite ledger is
written in MongoDB mode. The prototype projection is bounded to 50,000 rows.
Existing SQLite records migrate only into an empty MongoDB ledger; the source
is preserved. Setting SHOPSYNC_DB explicitly selects the legacy ledger.

Ollama uses Qwen 0.5B for owner routing and 1.5B for customer intent. Replies
use saved catalogue and policy facts. Language is constrained by filtered
script/vocabulary hints. Startup primes both models. Private models, keys,
databases and screenshots live in ignored local files.

Facebook, Instagram, courier and payment setup include clearly labelled local
sandboxes. Live WhatsApp/Meta/Whapi and Safepay adapters require your own provider
credentials and provider setup. Local payment simulation transfers no money.

Optional HTTPS: `./Start-ShopSync.ps1 -Https`. Certificates are generated under
data/local-tls and verified against the local CA. Browser trust requires you
to review and trust that CA; the launcher does not change Windows trust.

Verification: `node frontend/scripts/verify-uc-flows.mjs` uses isolated Chrome,
separate test ports, and a disposable MongoDB database. Evidence is saved under
data/verification. The complete nine-step browser workflow passed on 2026-12-08.
The nine-case multilingual local-model sample passed; this is a small synthetic
sample, not a guarantee of accuracy on unseen customer requests.
