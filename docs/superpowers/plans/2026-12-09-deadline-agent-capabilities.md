# Deadline Agent Capabilities Implementation Plan

**Goal:** Add useful bounded agent reasoning, clarification and conversation memory to existing owner/customer flows without replacing guarded commerce services.

**Architecture:** Shared LangGraph decide/tool/observe loop with typed decisions, fixed tool registry, deadline/iteration limits, grounded final responses and no model-authorized money movement. Owner routing respects successful model labels. Customer tools use authenticated channel context, durable conversation memory, draft summaries and separate explicit confirmation. Preserve human takeover and existing webhook/outbox paths.

**Stack:** Existing FastAPI, LangGraph, MongoDB, Ollama/Gemini adapters, React/Vite.

- [x] Write failing tests for the loop, tool validation, observation-driven follow-up, repeated call limits and grounding.
- [x] Implement shared runtime and provider adapter with no import-time provider calls.
- [x] Add owner conversation context and stop keyword union on successful classification; clarify unsupported ambiguous targets.
- [x] Add customer catalogue/policy/order tools and durable draft/entity memory; integrate storefront, demo and verified messaging paths.
- [x] Confirm mutations only through existing authenticated services after an explicit pending-action confirmation; preserve approvals and replay safety.
- [x] Run focused regression tests and one live local-model check; verify frontend behavior and build if changed.
- [x] Request focused review, fix important findings, document verified capabilities and limitations. Do not push.
