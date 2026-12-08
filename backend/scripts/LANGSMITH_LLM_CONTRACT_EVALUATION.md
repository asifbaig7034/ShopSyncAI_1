# Mocked LLM contract evaluation

This extends the earlier isolated safety-contract runner without changing the application. It re-runs the three existing project test modules for Gemini routing, Ollama routing and customer model outage. They exercise mocked provider responses, retries, invalid labels and selected customer handover/privacy paths. There are three LangSmith rows, one per module; they are not 25 separately scored LangSmith cases.

The subprocess harness uses a fresh temporary working directory and a scrubbed environment; no LangSmith/provider key is inherited. The Windows-compatible network guard denies ordinary Python network connections, with only an internal Windows socketpair exception. This is best-effort isolation rather than an OS sandbox. The target tests use synthetic data and mock provider calls. No real model, WhatsApp delivery, customer database or order is used. Existing application and graph tracing settings are unchanged.

Install the previously supplied safety-contract evaluation patch and its Windows fix first. From the project root:

```powershell
python -m unittest backend.tests.test_langsmith_llm_contract_eval -v
python backend/scripts/evaluate_langsmith_llm_contracts.py --output shopsync-llm-contracts-eval.json
```

Only after all three groups pass, optionally upload synthetic group names/counts and scores. Each invocation creates a new LangSmith dataset and experiment and re-runs the test groups. The first local pass guards upload but final row feedback should still be checked in LangSmith. Don't paste your key into chat.

```powershell
$keySecure = Read-Host 'LangSmith API key' -AsSecureString
$env:LANGSMITH_API_KEY = [System.Net.NetworkCredential]::new('', $keySecure).Password
Remove-Variable keySecure
try {
    python backend/scripts/evaluate_langsmith_llm_contracts.py --langsmith --output shopsync-llm-contracts-eval.json
    $result = $LASTEXITCODE
} finally {
    Remove-Item Env:LANGSMITH_API_KEY -ErrorAction SilentlyContinue
}
if ($result -ne 0) { throw 'Evaluation or upload failed.' }
```

These tests do not demonstrate live model accuracy, token/cost usage, real provider availability or the UC-2 three-second routing requirement. Full isolated runs and LangSmith upload were not verified in the review environment because backend dependencies and credentials were unavailable.
