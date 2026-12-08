# Customer budget helper evaluation

This measures only the project's `customer_budget` helpers, using a fictional six-product catalogue and 55 draft, largely templated cases. The harness calls the actual budget parser and suggestion function, but supplies the language explicitly. It does **not** run customer chat, automatic language detection, an LLM, storefront, approval, order or WhatsApp flow. There is no database or external side effect. The dataset needs human review and expansion; its score is not overall agent accuracy.

The `fixture_catalogue_consistency` evaluator checks catalogue, price, stock and budget for synthetic product lines in the helper's current output format. It is not a complete safety or hallucination check. Language matching, customer authorization, and complaint routing are not evaluated.

From the project root in PowerShell, run:

```powershell
python -m unittest backend.tests.test_langsmith_customer_budget_eval -v
python backend/scripts/evaluate_langsmith_customer_budget.py --output shopsync-customer-budget-evaluation.json
```

Optionally upload only synthetic cases and results to LangSmith:

```powershell
$env:LANGSMITH_API_KEY = Read-Host 'LangSmith API key'
python backend/scripts/evaluate_langsmith_customer_budget.py --langsmith --output shopsync-customer-budget-evaluation.json
Remove-Item Env:LANGSMITH_API_KEY
```

Each upload creates a unique dataset and experiment. Confirm the experiment and scores in LangSmith; never place real customer data or secrets in the dataset. No LangSmith upload was verified in the review environment.
