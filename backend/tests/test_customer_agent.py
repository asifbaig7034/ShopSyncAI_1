import pytest
from backend.tests.test_uc04_orders import owner_orders, product
from backend.app.application.services import customer_service, customer_agent
from backend.app.application.services.order_engine import service

@pytest.fixture
def agent_context(owner_orders):
    client,db,headers,_=owner_orders
    item=product(client,headers,stock=5)
    owner=db.owners.find_one({"role":"owner","demo":False})
    cid=customer_service._id(str(owner["_id"]),"923001234567")
    customer_service._ensure_conversation(db,owner,"923001234567")
    return db,owner,cid,item


def scripted(*decisions):
    it=iter(decisions)
    return lambda *a:next(it)

def tool(name,**args):return {"kind":"tool","tool":name,"arguments":args}
def final(*ids):return {"kind":"final","observation_ids":list(ids)}


def test_catalogue_answer_comes_from_records_and_memory_survives_next_turn(agent_context):
    db,owner,cid,item=agent_context
    result=customer_agent.respond(db,owner,cid,"Show shirts","msg-1","en",model=scripted(tool("search_catalogue",query="tee"),final(0)))
    assert "Cotton Tee" in result["reply"]
    assert "1,500" in result["reply"]
    customer_agent.respond(db,owner,cid,"I want that one","msg-2","en",model=scripted(tool("select_product",product_id=item["id"],quantity=1),final(0)))
    result=customer_agent.respond(db,owner,cid,"Make it two","msg-3","en",model=scripted(tool("update_draft",quantity=2,address="",phone="",payment=""),final(0)))
    assert "2" in result["reply"]
    memory=db.conversations.find_one({"_id":cid})["agent_memory"]
    assert memory["quantity"]==2
    assert memory["selected_product_id"]==item["id"]


def test_ambiguous_product_cannot_be_silently_selected(agent_context):
    db,owner,cid,item=agent_context
    other=service.add_product("TEE-02","Other Tee",120000,5)
    customer_agent.respond(db,owner,cid,"Show tees","msg-1","en",model=scripted(tool("search_catalogue",query="tee"),final(0)))
    result=customer_agent.respond(db,owner,cid,"I want that shirt","msg-2","en",model=scripted(tool("select_product",product_id=item["id"],quantity=1),final(0)))
    assert "choose" in result["reply"].lower()
    assert not db.conversations.find_one({"_id":cid})["agent_memory"].get("selected_product_id")


def test_negated_cancellation_cannot_create_pending_mutation(agent_context):
    db,owner,cid,item=agent_context
    result=customer_agent.respond(db,owner,cid,"Do not cancel order AAAAAAAAAAAAAAAA; show its status","msg-1","en",model=scripted(tool("propose_order_action",action="cancel",order_id="A"*16,reason=""),final(0)))
    assert "no order action" in result["reply"].lower()
    assert not db.conversations.find_one({"_id":cid})["agent_memory"].get("pending_action")


def test_human_takeover_prevents_any_model_call(agent_context):
    db,owner,cid,item=agent_context
    db.conversations.update_one({"_id":cid},{"$set":{"mode":"human"}})
    def forbidden(*args):raise AssertionError("model called during human takeover")
    assert customer_agent.respond(db,owner,cid,"Hi","msg-1","en",model=forbidden) is None


def test_model_failure_is_honest_handover_and_keeps_records(agent_context):
    db,owner,cid,item=agent_context
    def unavailable(*args):raise TimeoutError()
    result=customer_agent.respond(db,owner,cid,"What is its price?","msg-1","en",model=unavailable)
    assert result["status"]=="handover"
    assert service.product_list()[0]["stock_qty"]==5


def test_order_draft_needs_new_confirmation_and_replay_does_not_deduct_twice(agent_context):
    db,owner,cid,item=agent_context
    customer_agent.respond(db,owner,cid,"Cotton Tee","m1","en",model=scripted(tool("select_product",product_id=item["id"],quantity=1),final(0)))
    customer_agent.respond(db,owner,cid,"Ship to Main Street Lahore, COD","m2","en",model=scripted(tool("update_draft",quantity=0,address="Main Street Lahore",phone="",payment="COD"),final(0)))
    result=customer_agent.respond(db,owner,cid,"Show my summary","m3","en",model=scripted(tool("review_order"),final(0)))
    memory=db.conversations.find_one({"_id":cid})["agent_memory"]
    oid=memory["order_id"]
    assert service.get_order(oid)["status"]=="DRAFT"
    assert service.product_list()[0]["stock_qty"]==5
    assert "YES" in result["reply"]
    customer_service._append(db,str(owner['_id']),cid,customer_service._message('out-m3','assistant',result['reply']))
    # Even a malicious model cannot consume a pending confirmation itself.
    blocked=customer_agent.respond(db,owner,cid,"Not yet","m4","en",model=scripted(tool("apply_pending"),final(0)))
    assert service.get_order(oid)["status"]=="DRAFT"
    # Re-review after a negative response cancels the earlier pending action.
    result=customer_agent.respond(db,owner,cid,"Show summary again","m4b","en",model=scripted(tool("review_order"),final(0)))
    customer_service._append(db,str(owner['_id']),cid,customer_service._message('out-m4b','assistant',result['reply']))
    result=customer_agent.respond(db,owner,cid,"YES","m5","en",model=scripted())
    assert service.get_order(oid)["status"]=="CONFIRMED"
    assert service.product_list()[0]["stock_qty"]==4
    customer_agent.respond(db,owner,cid,"YES","m5","en",model=scripted())
    assert service.product_list()[0]["stock_qty"]==4


def test_refund_is_submitted_for_owner_review_not_paid(agent_context):
    db,owner,cid,item=agent_context
    order=service.create_draft("923001234567","Buyer",[{"product_id":item["id"],"quantity":1}],"Main Street Lahore","COD","unit-refund-order")
    service.confirm(order["id"])
    result=customer_agent.respond(db,owner,cid,f"Refund order {order['id']} because damaged","r1","en",model=scripted(tool("propose_order_action",action="refund",order_id=order["id"],reason="damaged"),final(0)))
    assert service.get_order(order["id"])["return_request"] is None
    customer_service._append(db,str(owner['_id']),cid,customer_service._message('out-r1','assistant',result['reply']))
    customer_agent.respond(db,owner,cid,"YES","r2","en",model=scripted())
    saved=service.get_order(order["id"])
    assert saved["return_request"]["status"]=="PENDING"
    assert saved["payment_status"]=="UNPAID"


def test_another_customer_order_cannot_be_read(agent_context):
    db,owner,cid,item=agent_context
    order=service.create_draft("923009999999","Other",[{"product_id":item["id"],"quantity":1}],"Private Address","COD","unit-other-order")
    result=customer_agent.respond(db,owner,cid,f"Show order {order['id']} status","s1","en",model=scripted(tool("get_order",order_id=order["id"]),final(0)))
    assert result["status"]=="handover"
    assert "Private Address" not in result["reply"]


def test_unpublished_confirmation_cannot_execute_on_yes(agent_context):
    db,owner,cid,item=agent_context
    order=service.create_draft("923001234567","Buyer",[{"product_id":item["id"],"quantity":1}],"Main Street Lahore","COD","unit-hidden-order")
    service.confirm(order["id"])
    customer_agent.respond(db,owner,cid,f"Cancel order {order['id']}","hidden1","en",model=scripted(tool("propose_order_action",action="cancel",order_id=order["id"],reason=""),final(0)))
    # No assistant message was published by the channel. YES must not act.
    result=customer_agent.respond(db,owner,cid,"YES","hidden2","en",model=scripted())
    assert service.get_order(order["id"])["status"]=="CONFIRMED"
    assert result["status"]=="handover"


def test_storefront_http_uses_agent_memory_and_human_takeover(owner_orders,monkeypatch):
    from backend.app.core.config import get_settings
    from backend.tests.test_uc03_owner_review_controls import _customer
    client,db,owner_headers,_=owner_orders
    item=product(client,owner_headers,stock=5)
    customer_headers=_customer(client,"Agent Buyer","agent-buyer@example.com")
    monkeypatch.setenv("LLM_PROVIDER","groq");monkeypatch.setenv("GROQ_API_KEY","unit-test-key");get_settings.cache_clear()
    from backend.app.infrastructure.integrations import customer_planner
    plans=iter([{'task':'browse'},{'task':'select','product_id':item['id']},{'task':'update','quantity':2}])
    calls=[]
    def planner(*args,**kwargs):
        calls.append(args[0]);return next(plans)
    monkeypatch.setattr(customer_planner,'plan_customer_task',planner)
    for i,text in enumerate(["Show products","I want that one","Make it two"]):
        result=client.post('/api/storefront/assistant/messages',headers=customer_headers,json={'text':text,'external_id':f'agent-http-{i}','kind':'query'})
        assert result.status_code==200,result.text
        assert not result.json()['needs_owner_review']
    cid=result.json()['conversation']['id']
    assert db.conversations.find_one({'_id':cid})['agent_memory']['quantity']==2
    assert client.get(f'/api/conversations/{cid}',headers=owner_headers).json()['conversation']['ai_mode']=='agentic'
    assert client.post(f'/api/conversations/{cid}/handover',headers=owner_headers,json={'mode':'human'}).status_code==200
    result=client.post('/api/storefront/assistant/messages',headers=customer_headers,json={'text':'What is the price?','external_id':'agent-http-human','kind':'query'})
    assert result.status_code==200
    assert result.json()['needs_owner_review']
    assert len(calls)==3


def test_first_ambiguous_request_discovers_choices_instead_of_handover(agent_context,monkeypatch):
    from backend.app.core.config import get_settings
    from backend.app.infrastructure.integrations import customer_planner
    db,owner,cid,item=agent_context
    monkeypatch.setenv('LLM_PROVIDER','groq');monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    monkeypatch.setattr(customer_planner,'plan_customer_task',lambda *a,**k:{'task':'select'})
    result=customer_agent.respond(db,owner,cid,'I want a shirt, which ones do you have?','first-choice','en')
    assert result['status']=='clarification'
    assert 'Cotton Tee' in result['reply']
    assert 'choose' in result['reply'].lower()
    assert service.list_orders()==[]


@pytest.mark.parametrize('include_reference',[True,False])
def test_first_named_product_price_question_does_not_dump_catalogue(agent_context,monkeypatch,include_reference):
    from backend.app.core.config import get_settings
    from backend.app.infrastructure.integrations import customer_planner
    db,owner,cid,item=agent_context
    service.add_product('OTHER-PRICE','Unrelated Hoodie',350000,5)
    monkeypatch.setenv('LLM_PROVIDER','groq');monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    plan={'task':'details'}
    if include_reference:plan['product_id']=item['id']
    monkeypatch.setattr(customer_planner,'plan_customer_task',lambda *a,**k:plan)
    result=customer_agent.respond(db,owner,cid,'What is the price of Cotton Tee?','first-price','en')
    assert result['status']=='completed'
    assert result['trace']==[{'tool':'product_details','status':'completed'}]
    assert 'Cotton Tee' in result['reply'] and '1,500.00' in result['reply']
    assert 'Unrelated Hoodie' not in result['reply'] and 'Current catalogue' not in result['reply']
    memory=db.conversations.find_one({'_id':cid})['agent_memory']
    assert not memory.get('selected_product_id') and not memory.get('order_id')


def test_detail_lookup_without_a_unique_target_asks_instead_of_guessing(agent_context,monkeypatch):
    from backend.app.core.config import get_settings
    from backend.app.infrastructure.integrations import customer_planner
    db,owner,cid,item=agent_context
    other=service.add_product('OTHER-PRICE','Unrelated Hoodie',350000,5)
    db.conversations.update_one({'_id':cid},{'$set':{'agent_memory':{'candidates':[item['id'],other['id']]}}})
    monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    monkeypatch.setattr(customer_planner,'plan_customer_task',lambda *a,**k:{'task':'details'})
    result=customer_agent.respond(db,owner,cid,'What is its price?','ambiguous-price','en')
    assert result['status']=='clarification'
    assert 'choose' in result['reply'].lower()
    assert '1,500' not in result['reply'] and '3,500' not in result['reply']


def test_explicit_product_reference_survives_large_catalogue_with_blank_skus(agent_context,monkeypatch):
    from backend.app.core.config import get_settings
    from backend.app.infrastructure.integrations import customer_planner
    db,owner,cid,item=agent_context
    for i in range(9):service.add_product('',f'A Unrelated Item {i}',350000,5)
    monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    def plan(message,memory,products,settings,timeout):
        assert products==[{'id':item['id'],'name':item['name']}]
        return {'task':'details','product_id':item['id']}
    monkeypatch.setattr(customer_planner,'plan_customer_task',plan)
    result=customer_agent.respond(db,owner,cid,'What is the price of Cotton Tee?','named-large-catalogue','en')
    assert result['status']=='completed' and '1,500.00' in result['reply']
    assert 'Unrelated' not in result['reply']


def test_provider_failure_is_reported_as_temporary_outage(agent_context,monkeypatch):
    from backend.app.core.config import get_settings
    monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    from backend.app.infrastructure.integrations import customer_planner
    db,owner,cid,item=agent_context
    def unavailable(*args,**kwargs):
        raise TimeoutError('provider timeout')
    monkeypatch.setattr(customer_planner,'plan_customer_task',unavailable)
    result=customer_agent.respond(db,owner,cid,'What is the price of Cotton Tee?','price-provider-timeout','en')
    assert result['status']=='handover' and result['reason']=='model_unavailable'
    assert 'temporarily unavailable' in result['reply']
    assert 'safely' not in result['reply']
    assert not db.conversations.find_one({'_id':cid})['agent_memory'].get('selected_product_id')


def test_storefront_provider_outage_does_not_block_next_question(owner_orders,monkeypatch):
    from backend.app.core.config import get_settings
    from backend.tests.test_uc03_owner_review_controls import _customer
    from backend.app.infrastructure.integrations import customer_planner
    client,db,headers,_=owner_orders
    item=product(client,headers,stock=5)
    customer=_customer(client,'Retry Buyer','retry-buyer@example.com')
    monkeypatch.setenv('GROQ_API_KEY','unit-test-key');get_settings.cache_clear()
    def unavailable(*args,**kwargs):raise TimeoutError('provider timeout')
    monkeypatch.setattr(customer_planner,'plan_customer_task',unavailable)
    url='/api/storefront/assistant/messages'
    first=client.post(url,headers=customer,json={'text':'What is the price of Cotton Tee?','external_id':'outage-first','kind':'query'})
    assert first.status_code==200,first.text
    assert not first.json()['needs_owner_review']
    cid=first.json()['conversation']['id']
    # Reproduce a thread already trapped by the previous implementation.
    db.conversations.update_one({'_id':cid},{'$set':{'mode':'human','handover_reason':'Customer agent needs owner assistance'}})
    monkeypatch.setattr(customer_planner,'plan_customer_task',lambda *a,**k:{'task':'details','product_id':item['id']})
    second=client.post(url,headers=customer,json={'text':'What is the price of Cotton Tee?','external_id':'outage-retry','kind':'query'})
    assert second.status_code==200,second.text
    assert not second.json()['needs_owner_review']
    assert '1,500.00' in second.json()['conversation']['messages'][-1]['text']
    assert client.post(f'/api/conversations/{cid}/handover',headers=headers,json={'mode':'human'}).status_code==200
    third=client.post(url,headers=customer,json={'text':'What is its price?','external_id':'owner-still-controls','kind':'query'})
    assert third.json()['needs_owner_review']
