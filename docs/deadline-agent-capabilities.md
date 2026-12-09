# Deadline agent capabilities

Implemented in the existing ayesha-dev implementation, without replacing order, payment, WhatsApp or approval services. No Git push was performed.

## Architecture

- `application/agent_runtime.py`: actual LangGraph decide -> tool -> observation -> decide cycle; validated registered tools, iteration/deadline limits, no repeated identical calls, observation-backed final answers, safe handover. Proposal tools terminate with their exact summary so model output cannot hide an action awaiting confirmation.
- `infrastructure/integrations/customer_planner.py`: one compact model-generated task and typed field plan per customer turn. Short references resolve only to known server-owned IDs; missing/ambiguous references return choices or clarification. This is actual local inference, not a keyword intent fallback. Startup primes inference using fictional input without running tools.
- `infrastructure/integrations/agent_model.py`: native tool calls plus schema-constrained owner read decisions with a stage-specific tool schema. Completed tools are removed from subsequent model choices. The installed lightweight model is configurable through AGENT_OLLAMA_MODEL, default qwen2.5:1.5b.
- `application/orchestrator/owner_agent.py`: model-directed specialist read tools. Recent owner conversation context is loaded from saved runs. Successful model classifications are no longer broadened with keyword matches. Existing human reviews and separate mutation approvals remain in place.
- `application/services/customer_agent.py`: catalogue/policy/order tools and conversation-scoped product, quantity and draft memory. Model chooses typed tools; business services validate their operations. Product selection is checked against displayed candidates, explicitly named products and ordinals. Tool-generated facts, not invented model prose, produce final product/order answers.

## Behavior

Customer storefront, simulated chat and verified Meta WhatsApp paths invoke the agent for natural-language requests. Exact legacy commands retain their original protocols. Whapi gets read-only agent tools; its order changes still require owner handling. Human takeover prevents model execution.

A customer can search, select an unambiguous product, change quantity/details, review the order summary and explicitly confirm it. Creating a draft does not book stock. Confirmation uses the existing order services, risk rules and transaction handling. Cancellation, returns and refunds need a separately confirmed pending proposal; refund approval is still the owner's decision.

Pending confirmation is scoped to the exact order/action and assistant reply ID/hash, expires after 15 minutes and requires a new exact YES/CONFIRM message. WhatsApp confirmation requires the summary to have reached provider acceptance/sent/delivered/read status. A published/accepted summary is not claimed to prove customer receipt. Negative/new messages clear old pending actions. An unpublished summary cannot authorize a mutation.

Every natural WhatsApp mutation revalidates the connected number, credential fingerprint, enabled agent, signed inbound provenance and customer-service window. Natural drafts use the existing verified-order link. Customer identity is never accepted from model arguments. Conversation memory lives in the existing document and is removed by the current erasure workflow.

## Configuration and limitations

AGENTIC_ENABLED defaults true. AGENT_CUSTOMER_BUDGET_SECONDS defaults 9 (maximum 9); AGENT_OWNER_BUDGET_SECONDS defaults 35. Local inference uses AGENT_OLLAMA_MODEL independently of the older customer intent model. No new framework or custom training is introduced.

The real-data customer loop uses Ollama. Existing Gemini synthetic permission is not silently expanded: owner Gemini reasoning is limited to demo owners and customer business tool observations are not uploaded to it. No provider keys were copied, printed or enabled as part of this implementation.

Simple catalogue/product/draft tools return their verified result directly after model selection, avoiding a second inference purely to restate facts. Owner read tools feed verified facts into model-generated prose; catalogue questions use the prompt-driven query path described below. The shared runtime supports iterative observation processing when a tool is nonterminal. Failure, repeated calls or budget exhaustion produces a clear fallback/handover. Owner fallback explicitly states when it uses saved records instead of successful specialist reasoning.

This is bounded tool use and limited session memory, not autonomous learning, a vector-memory platform, or an implementation of all six agents. No 85% held-out accuracy claim is made. The small local model can still ask unnecessary questions or hand over; failed/slow inference never authorizes a business action.

## Verification

Current evidence and exact counts are recorded in `data/verification/real-agent-testing-summary.md`. Real local-model diagnostics cover catalogue, ambiguity, product selection, quantity memory, negated cancellation, refund proposal, separate confirmation and human takeover. The focused diagnostic uses real SQLite and isolated mongomock chat storage; the separate full-stack check uses real MongoDB, FastAPI, SQLite, Ollama and an actual mobile Edge browser without intercepting requests.

Earlier live checks exposed model timeouts and invalid tool selection; those failed reports are preserved. Disk space has been freed, allowing real MongoDB tests. These checks establish the named examples, not held-out AI accuracy or production load performance. External WhatsApp delivery, courier booking and payment/refund processing are outside this agent verification.

No production customer records, messages, shipments, payments or refunds are created by these checks. Disposable synthetic database records are cleaned up.

## SRS mapping

| Requirement | Implementation | Evidence/limits |
|---|---|---|
| FR-04 / UC-2 natural language and enabled routing | Existing classifier + bounded specialist tools | No keyword union after successful model result; existing graph tests pass |
| FR-05 combined results | Existing coordinator composition and event services retained | Partial results/disabled agents preserved; no new six-agent claim |
| FR-06 / UC-3 language | Language context, preserved raw local message and localized grounded responses | Urdu UI smoke; broader language accuracy not established |
| FR-07 product/price/stock/delivery | Server-owned catalogue and policy tools | Grounded replies, candidate memory, alternatives from current stock |
| FR-08 complaints/handover | Existing complaint paths plus agent escalation | Human takeover regression passes |
| FR-09 / relevant UC-4 | Draft/status/cancellation/return/refund tools over existing services | Confirmation, replay and isolation checks; owner approval retained |
| NFR-02 privacy | Local real-data loop; identity-scoped memory; existing erasure | Erasure/account regressions pass |
| NFR-03 integrity | Reused transactional ledger, receipts and pending confirmation guards | No duplicate stock deduction in replay check |
| NFR-05 grounding/safety | Observation-backed answers and validated tools | Model cannot invent price/status or authorize refunds |
| UC-2 3-second routing | Existing classifier routing budget retained | Specialist processing measured separately; not a new load guarantee |
| UC-3 10-second simple reply | 9-second agent inference budget with safe failure | See current real API/browser evidence; cold inference may hand over |

## Run

Use this implementation folder, its private .env, and existing `Start-ShopSync.ps1`. Source reload loads code changes; restart after changing environment settings. The original IDE checkout remains an older version unless deliberately synchronized later.

Focused checks: `.\.venv\Scripts\python.exe -m pytest backend/tests/test_agent_runtime.py backend/tests/test_customer_agent.py -q`

Focused real-model diagnostic: `.\.venv\Scripts\python.exe -m backend.scripts.verify_real_agent_behaviour`

Mobile UI smoke: `cd frontend` then `node scripts/verify-agent-inbox-ui.mjs`.

Real MongoDB/API/mobile-browser check: `node frontend/scripts/verify-agents-real.mjs`. Run real inference checks sequentially on this CPU to avoid competing model requests.

## Prompt-driven owner replies (2026-12-09 correction)

The previous implementation selected fixed operations and published tool-written reply templates. That did not meet the requirement to answer the actual question. The enabled Ollama owner path now uses a LangGraph plan -> read -> compose flow for catalogue questions. The model generates a SQL SELECT over an isolated owner-only in-memory snapshot, then generates its own natural-language answer from the query result. Filtering, sorting, comparisons, counts and aggregates can be combined without adding keyword branches for individual prompts.

Only SELECT/reads of the snapshot products table and a small set of arithmetic/aggregate functions are authorized. Writes, application database access, system tables, extension loading and multi-statement queries are denied. Execution and result sizes are bounded. Generated numeric claims must occur in cited result rows. These checks do not prove general semantic AI accuracy.

Other owner read tools feed their verified records to model-generated prose. Transactional confirmation summaries and explicit approval protocols remain exact because they authorize business actions; they are not ordinary informational answers.

Enabled local AI routing does not fall back to keyword-generated answers. Inference failure is labelled `ai-unavailable` or reported as an analysis failure, and no unrelated catalogue template is substituted. The legacy rules demo remains available only outside the enabled local AI path.

AGENT_ROUTING_BUDGET_SECONDS defaults to 5 seconds; the coordinator still reports when routing exceeds the SRS 3-second target. AGENT_OWNER_BUDGET_SECONDS defaults to 35 seconds to cover query planning and answer generation on CPU. These changes prioritize actual prompt interpretation over an unreliable short timeout, and do not establish the SRS latency target for all prompts.

The optional Gemini catalogue adapter is prepared behind OWNER_CATALOGUE_PROVIDER=gemini and OWNER_CATALOGUE_CLOUD_CONSENT=true, both requiring deliberate configuration. Default remains local Ollama. Consent is pending; no active environment/key change has been made. Customer/order record composition explicitly stays local. Only catalogue-only historical exchanges are eligible for cloud context, and obvious phone/email/reference identifiers are removed. No broad semantic-accuracy claim is made for the local 1.5B model.

Invalid read queries now produce an observation that the model can use for one repair attempt. Both attempts use the same snapshot authorizer and overall deadline. Repeated invalid queries stop; there is no template fallback. OWNER_CATALOGUE_OLLAMA_MODEL and OWNER_ROUTER_OLLAMA_MODEL can isolate a stronger owner model from customer inference; they remain unset until real behavior is verified.
