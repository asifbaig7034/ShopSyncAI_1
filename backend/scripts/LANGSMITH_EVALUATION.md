# ShopSync AI: initial LangSmith evaluation

## Scope and safety

This first experiment measures only `intent_router.detect_intents`, the local rule-based owner router. It does not execute the owner graph, LLM, customer agent, WhatsApp, payments, stock updates, approvals or real accounts. It cannot measure their quality or safety. The 68 synthetic cases are draft reference labels, not expert-reviewed or a full agent evaluation. Never put real names, messages, phone numbers, credentials or customer data into the dataset.

Existing graph tracing remains opt-in and restricted to demo-owner synthetic requests; production/customer tracing and a full privacy review are not provided. Finance, market, risk and social agent module files in the supplied snapshot are empty. Quality, safety, authorization, WhatsApp, production alerts, tool trajectories, LLM judge, token/cost and experiment comparisons need separate implementation and validation. The router timer covers just the rule function, not the complete 3-second routing requirement.

## Run from the project root (PowerShell)

```powershell
python -m unittest backend.tests.test_langsmith_owner_router_eval -v
python backend/scripts/evaluate_langsmith_owner_router.py --output shopsync-router-evaluation.json
```

For optional LangSmith upload (requires network, access and installed project dependencies), set the key locally. This uploads only the synthetic dataset, actual rule results, traces and evaluation feedback to your LangSmith workspace. Never paste the key into chat or commit it.

```powershell
$env:LANGSMITH_API_KEY = Read-Host 'LangSmith API key'
python backend/scripts/evaluate_langsmith_owner_router.py --langsmith --output shopsync-router-evaluation.json
Remove-Item Env:LANGSMITH_API_KEY
```

Each upload makes a new uniquely named dataset and experiment. Inspect the experiment in LangSmith and confirm rows and feedback; a local test passing does not verify remote uploads. This script does not compare models or invoke a judge. Do not interpret the draft exact-match result as overall agent accuracy. Human review of reference labels is needed before setting a pass threshold.

## Initial local check

On the supplied snapshot, the offline rule function matched 66 of 68 draft cases. `List current shipments` and `Show me competitors` did not match their expected labels. These are keyword-router observations, not confirmed failures of the full owner chat, which may use additional routing paths. Local result varies if code or examples change.

The helper's unit tests and syntax compilation passed in the review environment. The full project test suite and an actual LangSmith upload were not run there because backend dependencies and credentials were unavailable. Run the existing backend test suite in your configured project environment after applying the patch.
