# Synthetic customer demo-conversation evaluation

This evaluates the actual `customer_service.receive_demo_message` with 12 draft greeting, request-for-human and complaint prompts in English, Roman Urdu and Urdu. Every call uses a new mongomock database and fictional owner; no live account, WhatsApp or customer data is accessed. Catalogue and model classification are stubbed; order command execution and outgoing sockets are blocked. The result checks the reported language, human/bot mode, complaint record and whether a customer message is saved in the owner inbox.

It does not evaluate automatic LLM intent recognition, multi-turn conversations, actual order confirmation, customer authorization/isolation across owners, or WhatsApp delivery. The cases are a small initial sample and need independent review, not a complete agent accuracy measure. The evaluation runs synchronously with `max_concurrency=0` because it temporarily overrides environment and socket settings.

The runner requires the project's installed backend dependencies, including mongomock and pymongo. From project root in PowerShell:

```powershell
python -m unittest backend.tests.test_langsmith_customer_conversation_eval -v
python backend/scripts/evaluate_langsmith_customer_conversation.py --output shopsync-customer-conversation-eval.json
```

If any rows fail, inspect the local JSON report. A dependency/setup error is recorded as an execution error, not a successful row. Use only a disposable test environment. Explicitly opt in to the upload of synthetic examples and results:

```powershell
$env:LANGSMITH_API_KEY = Read-Host 'LangSmith API key'
python backend/scripts/evaluate_langsmith_customer_conversation.py --langsmith --output shopsync-customer-conversation-eval.json
Remove-Item Env:LANGSMITH_API_KEY
```

Each upload creates a new dataset and experiment. Check every run and feedback in LangSmith; upload is skipped if local execution encounters errors. The real service execution and remote upload were not verified in the review environment because project dependencies and credentials were unavailable there.
