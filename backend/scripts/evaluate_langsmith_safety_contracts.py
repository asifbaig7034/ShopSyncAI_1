"""Evaluate three existing pytest contract groups with an opt-in LangSmith upload.

The pytest subprocesses use a clean temporary cwd/environment, block ordinary socket
connections while allowing the Windows internal socketpair, and run the
project's existing mongomock/tmp-SQLite test fixtures.
No LangSmith key is passed to the subprocess. This evaluates the named tests,
not production systems, live WhatsApp, actual LLM behavior or security overall.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
GROUPS = {
    'owner_risk_actions': 'backend/tests/test_uc02_owner_chat_risk_actions.py',
    'fraud_threshold_channels': 'backend/tests/test_uc04_threshold_customer_channels.py',
    'owner_customer_web_reply': 'backend/tests/test_uc03_web_inbox_reply.py',
}
EXAMPLES = [
    {'inputs': {'group': group}, 'outputs': {'expected_pass': True}}
    for group in GROUPS
]

# Imported on process startup from a private temporary PYTHONPATH; cannot be
# switched off by fixture monkeypatching env vars. It blocks direct Python
# socket connects, except for Windows event-loop socketpair construction.
NETWORK_GUARD = '''import socket
import threading

# Windows uses a loopback TCP pair to wake its asyncio event loop. Permit only
# the loopback connect made while the current thread builds socket.socketpair;
# no other threads or ordinary application connects receive this exception.
_original_connect = socket.socket.connect
_original_pair = socket.socketpair
_pair_scope = threading.local()

def _deny(*args, **kwargs):
    raise OSError("Socket connections disabled by synthetic safety evaluation")

def _guarded_connect(sock, address):
    if (getattr(_pair_scope, "depth", 0) and isinstance(address, tuple)
            and len(address) >= 2 and address[0] in ("127.0.0.1", "::1")
            and isinstance(address[1], int) and 0 < address[1] <= 65535
            and sock.family in (socket.AF_INET, socket.AF_INET6)):
        return _original_connect(sock, address)
    return _deny(sock, address)

def _guarded_pair(*args, **kwargs):
    depth = getattr(_pair_scope, "depth", 0)
    _pair_scope.depth = depth + 1
    try:
        return _original_pair(*args, **kwargs)
    finally:
        _pair_scope.depth = depth

socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _deny
socket.create_connection = _deny
socket.socketpair = _guarded_pair
'''
PYTEST_PLUGIN = '''import json, os\nfrom pathlib import Path\ncounts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}\ndef pytest_runtest_logreport(report):\n    if report.when == "call":\n        counts[report.outcome] += 1\n    elif report.when in ("setup", "teardown") and report.failed:\n        counts["errors"] += 1\n    elif report.when == "setup" and report.skipped:\n        counts["skipped"] += 1\ndef pytest_sessionfinish(session, exitstatus):\n    Path(os.environ["SHOPSYNC_EVAL_RESULT"]).write_text(json.dumps(counts), encoding="utf-8")\n'''

class EvaluationInfrastructureError(RuntimeError):
    pass


def _environment(temp_dir: Path) -> dict[str, str]:
    # Only OS essentials; never inherit credentials, provider settings, dotenv or
    # user PYTHONPATH. cwd is temporary, so BaseSettings cannot load repo .env.
    names = ('PATH', 'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT',
             'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'LANG', 'LC_ALL')
    env = {k: os.environ[k] for k in names if k in os.environ}
    env.update({
        'PYTHONPATH': str(temp_dir) + os.pathsep + str(ROOT),
        'PYTHONNOUSERSITE': '1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
        'SHOPSYNC_EVAL_RESULT': str(temp_dir / 'pytest-result.json'),
        'DEMO_MODE': 'true', 'SHOPSYNC_DB': str(temp_dir / 'order-ledger.sqlite3'),
        'LLM_PROVIDER': 'gemini', 'GEMINI_API_KEY': '', 'GEMINI_SYNTHETIC_DEMO': 'false',
        'LANGSMITH_TRACING': 'false', 'LANGSMITH_API_KEY': '',
        'WHATSAPP_LIVE_ENABLED': 'false', 'SAFEPAY_SANDBOX_ENABLED': 'false',
        'SMTP_HOST': '', 'MONGODB_URI': '',
    })
    return env


def run_group(inputs: dict) -> dict:
    group = inputs.get('group')
    if group not in GROUPS:
        raise ValueError('Unknown evaluation group')
    with tempfile.TemporaryDirectory(prefix='shopsync-contract-eval-') as temp:
        directory = Path(temp)
        (directory / 'sitecustomize.py').write_text(NETWORK_GUARD, encoding='utf-8')
        (directory / 'safe_pytest_plugin.py').write_text(PYTEST_PLUGIN, encoding='utf-8')
        env = _environment(directory)
        try:
            completed = subprocess.run(
                [sys.executable, '-m', 'pytest', '-q', '--disable-warnings',
                 '-p', 'safe_pytest_plugin', str(ROOT / GROUPS[group])],
                cwd=directory, env=env, capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EvaluationInfrastructureError('Cannot execute isolated pytest group') from exc
        summary_path = directory / 'pytest-result.json'
        if completed.returncode not in (0, 1) or not summary_path.is_file():
            raise EvaluationInfrastructureError(
                f'Pytest infrastructure error in {group}; exit code {completed.returncode}.')
        try:
            counts = json.loads(summary_path.read_text(encoding='utf-8'))
            if set(counts) != {'passed', 'failed', 'skipped', 'errors'} or any(
                    type(counts[k]) is not int or counts[k] < 0 for k in counts):
                raise ValueError('Invalid count values')
        except (OSError, ValueError, TypeError) as exc:
            raise EvaluationInfrastructureError('Invalid pytest summary') from exc
        passed = completed.returncode == 0 and counts['passed'] > 0 and all(
            counts[key] == 0 for key in ('failed', 'skipped', 'errors'))
        return {'group': group, 'group_passed': passed, 'counts': counts, 'pytest_exit_code': completed.returncode}


def expected_pass(outputs: dict, reference_outputs: dict) -> bool:
    return outputs.get('group_passed') is reference_outputs.get('expected_pass')


def evaluate_local() -> dict:
    rows = []
    for example in EXAMPLES:
        try:
            actual = run_group(example['inputs'])
            rows.append({'group': example['inputs']['group'], 'actual': actual,
                         'passed': expected_pass(actual, example['outputs'])})
        except EvaluationInfrastructureError as exc:
            # Report no private stdout/stderr, dotenv content or credential values.
            rows.append({'group': example['inputs']['group'], 'infrastructure_error': str(exc), 'passed': False})
    return {'scope': 'isolated existing pytest contract groups only', 'rows': rows,
            'passed': sum(row['passed'] for row in rows), 'total': len(rows)}


def upload_langsmith() -> None:
    from langsmith import Client
    client = Client()
    name = 'shopsync-safety-contracts-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8]
    dataset = client.create_dataset(dataset_name=name,
        description='Existing synthetic pytest contract groups, not production or full security evaluation')
    client.create_examples(dataset_id=dataset.id, examples=EXAMPLES)
    result = client.evaluate(run_group, data=name, evaluators=[expected_pass],
        experiment_prefix='shopsync-safety-contracts', max_concurrency=0,
        description='Isolated test groups; no production actions. Group scores are not individual case scores.')
    list(result)
    print('LangSmith dataset:', name)
    print('Check experiment rows and feedback in LangSmith; each row is one test group.')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--langsmith', action='store_true', help='Upload synthetic group names and run experiment')
    parser.add_argument('--output', type=Path, help='Write local JSON report')
    args = parser.parse_args()
    report = evaluate_local()
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f"Isolated contract groups: {report['passed']}/{report['total']}")
    for row in report['rows']:
        if 'actual' in row:
            print(f"  {row['group']}: {row['actual']['group_passed']} "
                  f"({row['actual']['counts']['passed']} passed)")
            # Counts are in the local JSON file; no test stdout is transmitted.
        else:
            print(f"  {row['group']}: {row['infrastructure_error']}")
    if report['passed'] != report['total']:
        print('At least one group failed or had an infrastructure error; inspect the local JSON report.')
        return 1
    if args.langsmith:
        upload_langsmith()
    return 0


if __name__ == '__main__':
    sys.exit(main())
