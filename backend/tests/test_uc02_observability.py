"""Owner graph tracing is opt-in and never exports chat content in standard spans."""

from contextlib import contextmanager
from types import SimpleNamespace

from pydantic import SecretStr

from backend.app.infrastructure.integrations import observability


def test_owner_graph_tracing_is_explicitly_disabled_without_a_key(monkeypatch):
    calls = []

    @contextmanager
    def fake_context(**kwargs):
        calls.append(kwargs)
        yield

    monkeypatch.setattr(observability, "tracing_context", fake_context)
    monkeypatch.setattr(observability, "_private_client", lambda _key: (_ for _ in ()).throw(AssertionError("created client")))
    for enabled, key in [(False, "some-key"), (True, "")]:
        monkeypatch.setattr(observability, "get_settings", lambda: SimpleNamespace(
            demo_mode=True, langsmith_tracing=enabled, langsmith_api_key=SecretStr(key),
            langsmith_project="shopsync-uc2",
        ))
        with observability.owner_graph_tracing(demo_owner=True, message="Show stock"):
            pass
    assert calls == [{"enabled": False}, {"enabled": False}]


def test_owner_graph_tracing_hides_all_standard_span_content(monkeypatch):
    client_args = []
    contexts = []
    client = object()

    def fake_client(**kwargs):
        client_args.append(kwargs)
        return client

    @contextmanager
    def fake_context(**kwargs):
        contexts.append(kwargs)
        yield

    monkeypatch.setattr(observability, "Client", fake_client)
    monkeypatch.setattr(observability, "tracing_context", fake_context)
    monkeypatch.setattr(observability, "get_settings", lambda: SimpleNamespace(
        demo_mode=True, langsmith_tracing=True, langsmith_api_key=SecretStr("local-test-key"),
        langsmith_project="shopsync-uc2",
    ))
    observability._private_client.cache_clear()
    with observability.owner_graph_tracing(demo_owner=True, message="Show stock"):
        pass
    assert client_args == [{
        "api_key": "local-test-key", "hide_inputs": True, "hide_outputs": True,
        "hide_metadata": True, "omit_traced_runtime_info": True,
    }]
    assert contexts == [{"enabled": True, "client": client, "project_name": "shopsync-uc2"}]
    observability._private_client.cache_clear()


def test_real_owner_or_private_prompt_cannot_activate_external_traces(monkeypatch):
    contexts = []

    @contextmanager
    def fake_context(**kwargs):
        contexts.append(kwargs)
        yield

    monkeypatch.setattr(observability, "tracing_context", fake_context)
    monkeypatch.setattr(observability, "_private_client", lambda _key: (_ for _ in ()).throw(AssertionError("created client")))
    monkeypatch.setattr(observability, "get_settings", lambda: SimpleNamespace(
        demo_mode=True, langsmith_tracing=True, langsmith_api_key=SecretStr("local-test-key"),
        langsmith_project="shopsync-uc2",
    ))
    with observability.owner_graph_tracing(demo_owner=False, message="Show stock"):
        pass
    with observability.owner_graph_tracing(demo_owner=True, message="Show orders for maria@example.com"):
        pass
    assert contexts == [{"enabled": False}, {"enabled": False}]


def test_client_initialization_failure_disables_tracing_without_blocking_request(monkeypatch):
    contexts = []

    @contextmanager
    def fake_context(**kwargs):
        contexts.append(kwargs)
        yield

    monkeypatch.setattr(observability, "tracing_context", fake_context)
    monkeypatch.setattr(observability, "_private_client", lambda _key: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(observability, "get_settings", lambda: SimpleNamespace(
        demo_mode=True, langsmith_tracing=True, langsmith_api_key=SecretStr("local-test-key"),
        langsmith_project="shopsync-uc2",
    ))
    ran = False
    with observability.owner_graph_tracing(demo_owner=True, message="Show stock"):
        ran = True
    assert ran
    assert contexts == [{"enabled": False}]
