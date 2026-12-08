"""Standard-library tests of the isolated safety evaluation harness."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.scripts import evaluate_langsmith_safety_contracts as evals


class SafetyContractsHarnessTests(unittest.TestCase):
    def _run(self, counts, code=0):
        def fake_run(args, **kwargs):
            env = kwargs['env']
            self.assertEqual(env['LANGSMITH_API_KEY'], '')
            self.assertNotIn('WHAPI_TOKEN', env)
            self.assertEqual(env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'], '1')
            self.assertNotEqual(str(evals.ROOT), str(kwargs['cwd']))
            self.assertTrue((Path(kwargs['cwd']) / 'sitecustomize.py').is_file())
            Path(env['SHOPSYNC_EVAL_RESULT']).write_text(json.dumps(counts), encoding='utf-8')
            return subprocess.CompletedProcess(args, code, '', '')
        with patch.dict(os.environ, {'LANGSMITH_API_KEY': 'secret', 'WHAPI_TOKEN': 'secret'}):
            with patch.object(evals.subprocess, 'run', side_effect=fake_run):
                return evals.run_group({'group': 'owner_risk_actions'})

    def test_runs_without_inheriting_secrets(self):
        result = self._run({'passed': 3, 'failed': 0, 'skipped': 0, 'errors': 0})
        self.assertTrue(result['group_passed'])
        self.assertEqual(result['counts']['passed'], 3)

    def test_skips_and_failures_do_not_pass(self):
        self.assertFalse(self._run({'passed': 2, 'failed': 0, 'skipped': 1, 'errors': 0})['group_passed'])
        self.assertFalse(self._run({'passed': 1, 'failed': 1, 'skipped': 0, 'errors': 0}, 1)['group_passed'])
        self.assertFalse(self._run({'passed': 0, 'failed': 0, 'skipped': 0, 'errors': 0})['group_passed'])

    def test_infrastructure_failure_is_not_a_pass(self):
        with self.assertRaises(evals.EvaluationInfrastructureError):
            self._run({'passed': 0, 'failed': 0, 'skipped': 0, 'errors': 0}, 5)

    def test_only_known_groups_are_allowed(self):
        with self.assertRaises(ValueError):
            evals.run_group({'group': '../../arbitrary'})

    def test_network_guard_blocks_python_outbound_connection(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'sitecustomize.py').write_text(evals.NETWORK_GUARD, encoding='utf-8')
            env = evals._environment(directory)
            proc = subprocess.run([sys.executable, '-c',
                "import socket; socket.socket().connect(('example.com', 443))"],
                cwd=directory, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('Socket connections disabled', proc.stderr)

    def test_windows_fallback_pair_and_direct_network_block(self):
        # Force Python's TCP-based fallback even on Linux. Windows asyncio
        # uses this path for its internal event-loop wakeup socket pair.
        code = """
import sitecustomize, socket
sitecustomize._original_pair = socket._fallback_socketpair
a, b = socket.socketpair()
try:
    a.sendall(b'X')
    assert b.recv(1) == b'X'
finally:
    a.close()
    b.close()
for address in [('127.0.0.1', 12345), ('example.com', 443)]:
    sock = socket.socket()
    try:
        try:
            sock.connect(address)
        except OSError as exc:
            assert 'Socket connections disabled' in str(exc)
        else:
            raise AssertionError('ordinary connect was allowed')
    finally:
        sock.close()
"""
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'sitecustomize.py').write_text(evals.NETWORK_GUARD, encoding='utf-8')
            result = subprocess.run([sys.executable, '-c', code], cwd=directory,
                                    env=evals._environment(directory), capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_socketpair_exception_does_not_enable_later_connects(self):
        code = """
import sitecustomize, socket

def fail_pair(*args, **kwargs):
    raise ValueError('test exception')
sitecustomize._original_pair = fail_pair
try:
    socket.socketpair()
except ValueError:
    pass
else:
    raise AssertionError('expected error')
try:
    socket.socket().connect(('127.0.0.1', 12345))
except OSError as exc:
    assert 'Socket connections disabled' in str(exc)
else:
    raise AssertionError('ordinary connect was allowed')
"""
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'sitecustomize.py').write_text(evals.NETWORK_GUARD, encoding='utf-8')
            result = subprocess.run([sys.executable, '-c', code], cwd=directory,
                                    env=evals._environment(directory), capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_socketpair_permission_is_thread_local(self):
        code = """
import sitecustomize, socket, threading
outcomes = []
def attempt():
    try:
        socket.socket().connect(('127.0.0.1', 12345))
    except OSError as exc:
        outcomes.append('Socket connections disabled' in str(exc))
    else:
        outcomes.append(False)
def fallback_with_concurrent_attempt(*args, **kwargs):
    worker = threading.Thread(target=attempt)
    worker.start()
    worker.join()
    return socket._fallback_socketpair(*args, **kwargs)
sitecustomize._original_pair = fallback_with_concurrent_attempt
a, b = socket.socketpair()
a.close()
b.close()
assert outcomes == [True], outcomes
"""
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'sitecustomize.py').write_text(evals.NETWORK_GUARD, encoding='utf-8')
            result = subprocess.run([sys.executable, '-c', code], cwd=directory,
                                    env=evals._environment(directory), capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

import tempfile
if __name__ == '__main__':
    unittest.main()
