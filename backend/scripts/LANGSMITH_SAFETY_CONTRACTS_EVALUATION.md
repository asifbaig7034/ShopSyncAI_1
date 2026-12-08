# Synthetic safety-contract evaluation

Three rows wrap these existing project test modules: owner chat risk actions, fraud thresholds across customer channels, and owner reply visibility in the customer web inbox. The result for each row is pass only if at least one test ran and none failed, skipped or errored. This is a limited contract check, not all agents, production authorization, live WhatsApp, payments, full end-to-end agent accuracy or an LLM evaluation. The tests themselves use mongomock, disposable SQLite and fictional customers.

Each pytest subprocess runs in a fresh temporary cwd with a stripped environment, cleared provider keys, no repo .env, disabled pytest plugin autoload and a Python socket-connect block. LangSmith credentials are not passed to test subprocesses. This safety mechanism is best-effort isolation, not an operating-system sandbox. The guard allows loopback connections only inside the current thread while constructing `socket.socketpair`, which Windows asyncio uses internally; ordinary loopback and external connections remain blocked. This behavior is simulated in the harness tests but requires verification on Windows. The local JSON report contains only group names, counts, statuses and sanitized infrastructure errors; it does not capture pytest stdout/stderr. If a group fails, run the same existing pytest module normally in the project's established test environment to diagnose.

```powershell
python -m unittest backend.tests.test_langsmith_safety_contracts_eval -v
python backend/scripts/evaluate_langsmith_safety_contracts.py --output shopsync-safety-contracts-eval.json
```

After all local groups pass, set the LangSmith key locally and optionally run:

```powershell
$keySecure = Read-Host 'LangSmith API key' -AsSecureString
$env:LANGSMITH_API_KEY = [System.Net.NetworkCredential]::new('', $keySecure).Password
Remove-Variable keySecure
python backend/scripts/evaluate_langsmith_safety_contracts.py --langsmith --output shopsync-safety-contracts-eval.json
Remove-Item Env:LANGSMITH_API_KEY
```

Upload creates a fresh dataset/experiment and re-runs the groups; only synthetic group names, counts and results are included. The script will not initiate upload if the initial local groups failed or had execution errors. Review all experiment rows and scores: a link alone does not verify success. Actual full test suite and remote upload have not been verified in the review environment.
