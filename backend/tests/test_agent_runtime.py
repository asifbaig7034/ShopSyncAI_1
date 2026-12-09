import pytest
from backend.tests.test_uc04_orders import owner_orders
from backend.app.application.agent_runtime import run_agent, Tool


def test_model_observes_tool_result_and_selects_another_tool():
    decisions=[]
    def model(state,remaining):
        obs=state["observations"];decisions.append(len(obs))
        if not obs:return {"kind":"tool","tool":"search","arguments":{"query":"shirt"}}
        if len(obs)==1:
            assert obs[0]["data"]["product_id"]=="P1"
            return {"kind":"tool","tool":"stock","arguments":{"product_id":"P1"}}
        return {"kind":"final","observation_ids":[1]}
    tools={"search":Tool(lambda query:{"product_id":"P1","reply":"Shirt"},{"query":str}),"stock":Tool(lambda product_id:{"reply":"Shirt: 2 in stock"},{"product_id":str})}
    result=run_agent(model,tools,budget=2)
    assert result["reply"]=="Shirt: 2 in stock"
    assert decisions==[0,1,2]
    assert result["status"]=="completed"


def test_unknown_tool_and_unsupported_arguments_cannot_execute():
    calls=[]
    def model(state,remaining):
        if not state["observations"]:return {"kind":"tool","tool":"stock","arguments":{"product_id":"P1","owner_id":"other"}}
        assert state["observations"][0]["error"]=="Invalid tool arguments"
        return {"kind":"handover"}
    result=run_agent(model,{"stock":Tool(lambda **k:calls.append(k),{"product_id":str})},budget=2)
    assert not calls
    assert result["status"]=="handover"


def test_repeated_tool_calls_stop_and_never_repeat_effects():
    calls=[]
    result=run_agent(lambda *a:{"kind":"tool","tool":"quote","arguments":{}},{"quote":Tool(lambda:calls.append(1) or {"reply":"Quote"},{})},budget=2)
    assert len(calls)==1
    assert result["status"]=="handover"
    assert result["reason"]=="repeated_tool"


def test_fabricated_final_answer_is_not_published_without_observations():
    result=run_agent(lambda *a:{"kind":"final","reply":"The price is 1 rupee","observation_ids":[99]}, {},budget=2)
    assert result["status"]=="handover"
    assert "1 rupee" not in result.get("reply","")


def test_tool_failure_can_be_observed_and_recovered():
    def broken():raise RuntimeError("private credential")
    def model(state,remaining):
        if not state["observations"]:return {"kind":"tool","tool":"lookup","arguments":{}}
        assert "private credential" not in str(state)
        return {"kind":"clarify","question":"Which product do you mean?"}
    result=run_agent(model,{"lookup":Tool(broken,{})},budget=2)
    assert result["status"]=="clarification"


def test_keyword_rules_do_not_expand_successful_model_result(monkeypatch):
    from backend.app.application.orchestrator import coordinator
    monkeypatch.setattr(coordinator,"classify_owner_request",lambda text:(["stock"],"groq"))
    result=coordinator._classify({"full_request":"Do not show orders; show stock"})
    assert result["labels"]==["stock"]


def test_owner_specialist_publishes_verified_records_without_extra_inference(monkeypatch):
    from backend.app.application.orchestrator.owner_agent import answer
    from backend.app.application.agents import inventory_logistics
    seen=[]
    monkeypatch.setattr(inventory_logistics,"handle",lambda *a:"Stock: Cotton Tee: 5")
    def model(state,remaining):
        seen.append(len(state["observations"]))
        if not state["observations"]:return {"kind":"tool","tool":"read_records","arguments":{}}
        return {"kind":"final","observation_ids":[0]}
    result=answer(None,"owner","inventory_logistics","stock","Show stock",[],model=model)
    assert result["reply"]=="Stock: Cotton Tee: 5"
    assert seen==[0]
    assert result["citations"]==[0]


def test_terminal_quote_is_published_without_model_hiding_it():
    calls=[]
    def model(state,remaining):
        calls.append(1)
        return {"kind":"tool","tool":"quote","arguments":{}}
    result=run_agent(model,{"quote":Tool(lambda:{"reply":"Exact quote. Reply YES."},{},terminal=True)},budget=2)
    assert result["reply"]=="Exact quote. Reply YES."
    assert result["citations"]==[0]
    assert len(calls)==1


def test_real_owner_missing_key_does_not_start_inference(owner_orders,monkeypatch):
    from backend.app.application.orchestrator import owner_agent
    from backend.app.core.config import get_settings
    client,db,headers,_=owner_orders
    owner=db.owners.find_one({'role':'owner','demo':False})
    monkeypatch.setenv('LLM_PROVIDER','groq');monkeypatch.setenv('GROQ_API_KEY','');get_settings.cache_clear()
    def forbidden(*a,**k):raise AssertionError('Real business observations must not reach the synthetic cloud loop')
    monkeypatch.setattr(owner_agent,'make_model',forbidden)
    assert owner_agent.answer(db,str(owner['_id']),'customer_commerce','orders','Show orders',[]) is None


@pytest.mark.parametrize('tool,expected', [('count_catalogue','2 distinct products; 7 stock units'),('highest_price','Premium Jeans'),('lowest_price','Cotton Tee')])
def test_owner_catalogue_aggregates_all_saved_products(owner_orders,tool,expected):
    from backend.app.application.orchestrator.owner_agent import answer
    client,db,headers,_=owner_orders
    for sku,name,price,stock in [('TEE','Cotton Tee',150000,5),('JEAN','Premium Jeans',450000,2)]:
        assert client.post('/api/products',headers=headers,json={'sku':sku,'name':name,'price_cents':price,'stock_qty':stock}).status_code==201
    owner=db.owners.find_one({'role':'owner','demo':False})
    result=answer(db,str(owner['_id']),'inventory_logistics','products','Question',[],model=lambda *a:{'kind':'tool','tool':tool,'arguments':{}})
    assert result['status']=='completed'
    assert expected in result['reply']
    if tool=='highest_price':assert 'Cotton Tee' not in result['reply']


def test_enabled_local_ai_never_falls_back_to_keyword_templates(monkeypatch):
    from backend.app.application.orchestrator import coordinator
    from backend.app.core.config import get_settings
    monkeypatch.setenv('LLM_PROVIDER','groq');monkeypatch.setenv('GROQ_API_KEY','unit-test-key');monkeypatch.setenv('AGENTIC_ENABLED','true');get_settings.cache_clear()
    monkeypatch.setattr(coordinator,'classify_owner_request',lambda _: (None,'failed'))
    try:
        result=coordinator._classify({'full_request':'show me the most expensive product in my store'})
        assert result['labels']==[] and result['mode']=='ai-unavailable'
        assert 'no keyword or template' in result['warnings'][0]
    finally:get_settings.cache_clear()


def test_catalogue_analysis_is_shared_across_product_and_stock_routes(monkeypatch):
    from types import SimpleNamespace
    from backend.app.application.orchestrator import coordinator,owner_agent
    calls=[]
    def answer(*a):
        calls.append(1)
        return {'status':'completed','reply':'Generated answer','trace':[],'generative_catalogue':True}
    monkeypatch.setattr(owner_agent,'answer',answer)
    state={'meaningful':['products','stock'],'agent_settings':{'inventory_logistics':True},'pending_action':None,'full_request':'Question'}
    result=coordinator._run_domain(state,SimpleNamespace(context={'db':None,'owner_id':'owner'}),'inventory_logistics')
    assert len(calls)==1
    assert result['agent_results']=={'products':'Generated answer','stock':'Generated answer'}
