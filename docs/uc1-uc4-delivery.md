# UC-1 through UC-4 delivery record

Implemented on ayesha-dev with React/Vite, FastAPI, shared MongoDB, local
Ollama inference, limited staff access and labelled service sandboxes.
See local-run.md for startup and provider configuration.

Verified locally on 2026-12-08:

- Nine-step Chrome workflow passed: owner setup, manual orders and approvals,
  staff access/revocation, multilingual chat, checkout and received return,
  support replies, actual AI routing, privacy removal and emailed recovery.
- Frontend production build passed.
- Focused checks covered MongoDB transaction atomicity, duplicate/concurrent
  confirmations, migration, approval rules, privacy and encrypted connections.
- Three owner classifications met the three-second routing target. Nine
  synthetic multilingual customer cases passed; this is a small sample.
- Local HTTPS certificate verification passed without changing Windows trust.

Live providers require the business's credentials and provider setup. Local
payments are simulations. The commerce projection is bounded to 50,000 rows.
Production-load and live-provider certification are not claimed.
