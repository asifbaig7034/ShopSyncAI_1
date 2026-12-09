"""Bounded, non-financial checks of the supplied private provider credentials."""
import json
import subprocess
import sys
from dotenv import dotenv_values


def child(provider):
    import httpx
    values = dotenv_values('.env')
    with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
        if provider == 'meta':
            response = client.get('https://graph.facebook.com/v26.0/me', params={'fields': 'id'}, headers={'Authorization': 'Bearer ' + values.get('META_ACCESS_TOKEN', '')})
            data = response.json()
            error = data.get('error', {})
            print(json.dumps({'provider': provider, 'http': response.status_code, 'code': error.get('code'), 'subcode': error.get('error_subcode')}), flush=True)
        else:
            response = client.post('https://sandbox.api.getsafepay.com/client/passport/v1/token', headers={'X-SFPY-MERCHANT-SECRET': values.get('SAFEPAY_SANDBOX_SECRET_KEY', '')})
            print(json.dumps({'provider': provider, 'http': response.status_code}), flush=True)


if __name__ == '__main__':
    if len(sys.argv) > 1:
        try:
            child(sys.argv[1])
        except Exception as error:
            print(json.dumps({'provider': sys.argv[1], 'error': type(error).__name__}), flush=True)
    else:
        for provider in ('meta', 'safepay'):
            try:
                result = subprocess.run([sys.executable, '-m', 'backend.scripts.check_provider_access', provider], capture_output=True, text=True, timeout=20)
                print(result.stdout.strip() or json.dumps({'provider': provider, 'error': 'No response'}), flush=True)
            except subprocess.TimeoutExpired:
                print(json.dumps({'provider': provider, 'error': 'Connection deadline exceeded'}), flush=True)
