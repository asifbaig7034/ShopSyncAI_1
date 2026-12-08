# UC-2 implementation and SRS alignment

The attached ShopSync AI SRS places owner natural-language routing in **FR-04**
and cross-agent events plus a combined reply in **FR-05**. It calls this use case
**UC-2: Send Request to Orchestrator**. Its expanded description is on printed
pages 16-17. The SRS separates six eventual specialist agents, while FYP-1
focuses on a basic orchestrator and one or two functional agents.

| SRS behavior | UC-2 code location | Prototype limitation |
| --- | --- | --- |
| Authenticated Business Owner; at least one agent enabled | `core/security.py`, `api/routes/owner_chat.py`, `application/orchestrator/coordinator.py`, `api/routes/account.py` | UC-1 supplies a local real owner account, expiring session, owner-controlled agent switches, thresholds and order review rules, bounded settings audit, login throttling, password change/recovery, and Meta WhatsApp read verification. A separate invitation-only `/staff` portal has permission-limited stock and shipment actions, without owner dashboard access. The legacy demo token is only for local UC-2 verification. External channel and payment integrations remain pending. |
| LangGraph owner-request workflow | `application/orchestrator/coordinator.py`, `application/orchestrator/review_service.py` | A compiled `StateGraph` classifies, routes, reviews each enabled specialist sequentially when `review_agents=true`, combines the result, and saves the run. The Owner Chat UI enables review; the API defaults to `false` for backward compatibility. The remaining four specialist domains are not implemented. UC-4 uses its separate outbox/dispatcher. |
| Per-agent human review | `application/orchestrator/review_service.py`, `api/routes/owner_chat.py`, `frontend/src/features/assistant/OwnerChatPage.jsx` | LangGraph `interrupt()` pauses after each working agent draft. The signed-in owner can approve, edit or reject it through `/api/owner/chat/resume`. A refund proposal is still separately queued and is never executed by the chat graph. |
| Graph checkpoints and traces | `application/orchestrator/graph_runtime.py`, `application/orchestrator/review_service.py`, `infrastructure/integrations/observability.py` | MongoDBSaver persists checkpoints across restarts when `MONGODB_URI` points to real MongoDB; the disposable mongomock demo uses in-process memory only. Owner-scoped `/pending`, `/traces` and `/checkpoints` allow recovery and read-only inspection, not business-action replay. LangSmith traces are opt-in and restricted to fictional demo-owner prompts with hidden inputs, outputs and metadata. |
| LLM recognizes the request and selects relevant agents | `infrastructure/integrations/llm.py`, `infrastructure/integrations/ollama.py`, `application/orchestrator/intent_router.py` | Select Ollama (local model, no key) or Gemini (key and explicit synthetic-only flag). Both classifiers accept shipping, share a 2.5-second socket timeout budget across up to two attempts, and fall back with an owner-visible warning if the LLM is unavailable. A rules-only fallback does not fulfill the normal SRS LLM flow. Run `python -m backend.scripts.verify_uc2 --require-llm` with a running backend to verify a real LLM response. |
| Clarification before routing | `application/orchestrator/clarification.py`, `history.py` | A pending request retains its conversation ID; the stored clarification flag is displayed again when chat history reloads. Explicit unrelated questions receive an out-of-scope answer. |
| Relevant agents obtain stored business facts | `application/agents/customer_commerce.py`, `inventory_logistics.py` | Two specialist domains exist: the real owner reads the UC-4 SQLite ledger; the local demo owner reads fictional Mongo samples. They can propose three bounded business actions, but ledger writes require a second, explicit owner approval outside the graph. Other domains remain future work. |
| Combined reply, partial results if one agent fails | `application/orchestrator/coordinator.py`, `response_builder.py` | Unsupported domains are reported, never fabricated. |
| Agent events, audit and stored history | `application/events/`, `application/services/order_engine/agent_outbox.py`, `api/routes/agent_events.py` | UC-4 order/stock writes queue real events in the same SQLite transaction. A retrying bridge persists and fans them out in MongoDB; the owner's Agent activity screen displays them. Synthetic low-stock and demand events remain separate. Only two domains subscribe; risk holds remain owner-visible until UC-9 exists. Chat run, owner activity and audit are reconciled after an interrupted write, without duplicating the run. If MongoDB is not configured, in-memory records disappear on restart; SQLite outbox events persist. See `docs/uc2-real-events.md`. |
| Business actions require a separate owner decision | `application/services/approval_service.py`, `application/services/owner_action_decisions.py`, `application/orchestrator/coordinator.py`, `api/routes/owner_chat.py` | Exact saved order/product IDs may produce proposals to mark shipped, change a product price, or record a refund. The owner reviews each typed action after the agent draft and chooses Approve or Reject; execution rechecks the saved ledger state and cannot be performed by an agent draft approval or graph replay. Safepay refunds still require manual provider-side reimbursement, and marking shipped does not book a courier. Publishing remains future work. |
| Routing within 3 seconds, excluding agent work | `application/orchestrator/coordinator.py`, `infrastructure/integrations/llm.py`, `infrastructure/integrations/ollama.py`, `scripts/warm_ollama.py`, `scripts/measure_uc2_routing.py` | Provider socket attempts now share a 2.5-second deadline, leaving time for local routing work. Prime the local model and measure real LLM-classified requests on the target machine. OS scheduling, slow DNS, response streaming or cold model startup may still breach three seconds; the system measures and warns rather than claiming a hard end-to-end guarantee. |

## UC-2-only completion boundary

The LangGraph `StateGraph` coordinates the owner chat path; its two
working specialist handlers read bounded data and may prepare exact, typed
business-action proposals. A separately authenticated owner decision invokes
the local UC-4 order ledger. LangGraph does not
provide the LLM itself: a configured Ollama or Gemini classifier is needed
for a true model-based route; otherwise the UI labels local rules as a demo.
The order-event dispatcher is a separate component, not another LangGraph
graph or proof of autonomous business actions.

FR-04's owner request flow and the FYP-1 portion of FR-05 work with two
functional specialists: routing, clarification, combined/partial replies,
chat and audit records, and saved order/stock event coordination. The UC-4
SQLite outbox commits these events with their business changes, then retries
their delivery to the UC-2 dispatcher. Actual results and history persistence
require the configured MongoDB instance. Ollama and Gemini each retry a
transient classification failure once; a rules-only demo result is labelled
as such rather than counted as successful LLM routing.

The real-owner proposal route checks the UC-4 SQLite ledger and rejects
ambiguous or unknown order/product IDs. Shipment and pricing decisions update
only local order/product records after separate approval. A refund decision
requires an owner-supplied reason and records a local reversal; Safepay payment
reimbursement is a manual provider operation. Integration tests must pass in
the target Windows environment.

The remaining UC-2 runtime validation gap is the three-second routing target
under cold and idle-model conditions on the target machine. A warmed
three-request result does not establish a cold-start or all-request guarantee;
run `python -m backend.scripts.measure_uc2_routing` both immediately after a
cold model start and after warm-up, with an actual Ollama-classified response.
If a route exceeds three seconds, leave the SRS target open instead of
counting rules-only fallback as LLM compliance.

The SRS states that FYP-1 concentrates on a basic Orchestrator and one or
two working agents. Domain handlers for the remaining specialists and real
demand/fraud producers belong to their respective future use cases. UC-2
already defines their event names and records unsupported or unhandled
events without claiming a specialist processed them.

The SRS database figure includes `agent_runs`, `approval_requests`, and
`system_events`; this starter uses those names. An additional
`owner_chat_sessions` collection records clarification state because the SRS
`conversations` collection is for customer chats. MongoDB is a practical
implementation of the ObjectId-based schema but the SRS does not mandate
FastAPI, React, or MongoDB as products.

## Open SRS scope mismatch

FR-01 and FR-02 mention Staff accounts, while the final use-case diagram has
only Business Owner and Customer and NFR-01 restricts the dashboard to the
Business Owner. UC-1 now implements a **separate, invitation-only limited
staff portal** for stock restock and confirmed-order shipping. Staff tokens
cannot enter the owner dashboard, edit owner policy, approve refunds, manage
integrations or read customer conversations. Any broader staff role or
external-access requirement remains to be reconciled against the SRS before
claiming full UC-1 compliance. See `docs/uc1-completion.md`.

## Gemini free-tier limit

Google lists a free tier for `gemini-3.5-flash-lite`, with rate limits and
eligibility that depend on the project. The unpaid-service terms prohibit
sending sensitive, confidential or personal data. Use **fictional owner
prompts only**; do not connect the free-tier demo to real customer messages,
orders, personal data or confidential brand information. The no-key local
rules mode remains available for testing but does not fulfill UC-2's final
LLM-service requirement.

If a project refuses Gemini generation with HTTP 403, local Ollama is an
alternative to paying for provider access; it is a separate, real LLM
classifier, not a relabelled rules-only result. The Docker model and server
are local, while domain data continues to come from the application's DB.

Official documentation: https://ai.google.dev/gemini-api/docs/pricing
and https://ai.google.dev/gemini-api/terms
