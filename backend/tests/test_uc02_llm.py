"""Groq adapter contract checks; all model calls are mocked."""
import json
from types import SimpleNamespace
import pytest
from pydantic import SecretStr
from backend.app.infrastructure.integrations import llm


def settings(key='unit-test-key'):
    return SimpleNamespace(llm_provider='groq',groq_api_key=SecretStr(key),groq_model='openai/gpt-oss-20b',groq_timeout_seconds=60.0,agent_routing_budget_seconds=5.0)


@pytest.fixture(autouse=True)
def clear_model_cache():
    llm._configured_model.cache_clear()
    yield
    llm._configured_model.cache_clear()


def test_shared_chatgroq_configuration_and_cache_hide_key(monkeypatch):
    built=[]
    monkeypatch.setattr(llm,'ChatGroq',lambda **kw: built.append(kw) or object())
    assert llm.get_llm(settings()) is llm.get_llm(settings())
    assert len(built)==1
    assert built[0]['model']=='openai/gpt-oss-20b' and built[0]['timeout']==60
    assert built[0]['max_retries']==0 and built[0]['base_url']=='https://api.groq.com'
    assert 'unit-test-key' not in repr(built[0])


def test_structured_output_uses_same_prompt_schema_and_deadline(monkeypatch):
    calls=[]
    class Model:
        def with_structured_output(self,schema,**kw):
            calls.append((schema,kw));return self
        def invoke(self,messages,**kw):calls.append((messages,kw));return {'intents':['stock']}
    monkeypatch.setattr(llm,'get_llm',lambda *_:Model())
    messages=[{'role':'user','content':'Show stock'}];schema={'type':'object','properties':{'intents':{'type':'array'}}}
    assert llm.invoke_json(messages,schema,settings=settings(),timeout=3)=={'intents':['stock']}
    assert calls[0][0]['properties']==schema['properties']
    assert calls[0][1]=={'method':'json_schema','strict':False}
    assert calls[1][0]==messages and calls[1][1]['timeout']==3
    assert 'unit-test-key' not in json.dumps(calls)


def test_groq_classifies_known_labels_and_deduplicates(monkeypatch):
    monkeypatch.setattr(llm,'get_settings',settings)
    calls=[]
    def invoke(messages,schema,**kw):
        calls.append(messages);assert kw['timeout']<=5
        return {'intents':['stock','orders','stock']}
    monkeypatch.setattr(llm,'invoke_json',invoke)
    assert llm.classify_owner_request('Show stock and orders')==(['stock','orders'],'groq')
    assert len(calls)==1


def test_missing_key_and_private_prompts_never_call_model(monkeypatch):
    monkeypatch.setattr(llm,'invoke_json',lambda *a,**k:pytest.fail('Unexpected model call'))
    monkeypatch.setattr(llm,'get_settings',lambda:settings(''))
    assert llm.classify_owner_request('Show stock')==(None,'unconfigured')
    monkeypatch.setattr(llm,'get_settings',settings)
    assert llm.classify_owner_request('Check customer maria@example.com')==(None,'blocked')
    assert llm.classify_owner_request('Review order 923001234567')==(None,'blocked')


def test_invalid_model_labels_never_route(monkeypatch):
    monkeypatch.setattr(llm,'get_settings',settings)
    monkeypatch.setattr(llm,'invoke_json',lambda *a,**k:{'intents':['delete_all_orders']})
    assert llm.classify_owner_request('Show orders')==(None,'failed')


def test_transient_failures_still_share_one_bounded_retry_budget(monkeypatch):
    monkeypatch.setattr(llm,'get_settings',settings)
    monkeypatch.setattr(llm.time,'sleep',lambda _:None)
    attempts=[]
    def unavailable(*a,**k):attempts.append(k['timeout']);raise TimeoutError('unit-test outage')
    monkeypatch.setattr(llm,'invoke_json',unavailable)
    assert llm.classify_owner_request('Show stock')==(None,'failed')
    assert len(attempts)==2 and all(0<t<=5 for t in attempts)


def test_other_providers_cannot_be_selected():
    config=settings();config.llm_provider='unsupported'
    with pytest.raises(ValueError,match='must be groq'):llm.get_llm(config)


def test_backend_env_path_and_key_representation():
    from pathlib import Path
    from backend.app.core.config import Settings
    assert Path(Settings.model_config['env_file'][-1]).resolve()==Path('backend/.env').resolve()
    config=Settings(_env_file=None,groq_api_key='unit-test-key')
    assert config.llm_provider=='groq' and config.groq_timeout_seconds==60
    assert 'unit-test-key' not in repr(config)


def test_real_chatgroq_sdk_serializes_existing_union_schema_without_network(monkeypatch):
    import httpx
    from langchain_groq import ChatGroq
    from backend.app.infrastructure.integrations.agent_model import decision_schema,References
    from backend.app.application.agent_runtime import Tool
    requests=[]
    def respond(request):
        requests.append(request)
        body=json.loads(request.content)
        assert request.url.host=='api.groq.com' and body['model']=='openai/gpt-oss-20b'
        assert request.url.path=='/openai/v1/chat/completions'
        assert request.extensions['timeout']['read']==2
        content=json.dumps({'kind':'tool','tool':'read_records','arguments':{}})
        return httpx.Response(200,json={'id':'unit-completion','created':1,'object':'chat.completion','model':body['model'],
            'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':content}}],
            'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}})
    with httpx.Client(transport=httpx.MockTransport(respond),trust_env=False) as client:
        monkeypatch.setattr(llm,'ChatGroq',lambda **kw:ChatGroq(**kw,http_client=client))
        schema=decision_schema({'read_records':Tool(lambda:None,{})},[],References())
        result=llm.invoke_json([{'role':'user','content':'Show stock'}],schema,settings=settings(),timeout=2)
    assert result=={'kind':'tool','tool':'read_records','arguments':{}}
    assert json.loads(requests[0].content)['response_format']['type']=='json_schema'
