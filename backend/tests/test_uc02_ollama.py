"""Legacy filename: provider entry points now delegate only to Groq."""
from backend.app.infrastructure.integrations import ollama
from backend.scripts import warm_ollama


def test_legacy_classifier_delegates_to_shared_groq(monkeypatch):
    seen=[]
    monkeypatch.setattr(ollama,'classify_owner_request',lambda message:seen.append(message) or (['stock'],'groq'))
    assert ollama.classify_local_request('Show stock')==(['stock'],'groq')
    assert seen==['Show stock']


def test_legacy_warm_command_only_validates_groq_configuration(monkeypatch):
    seen=[]
    monkeypatch.setattr(warm_ollama,'get_llm',lambda settings:seen.append(settings))
    assert warm_ollama.warm_model('configuration')>=0
    assert seen==['configuration']
