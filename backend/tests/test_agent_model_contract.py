from backend.app.application.agent_runtime import Tool
from backend.app.infrastructure.integrations.agent_model import References, decision_schema


def test_internal_ids_are_shortened_and_only_known_aliases_are_resolved():
    refs=References()
    product='AB'*16;order='CD'*8
    value=refs.compact({'products':[{'id':product,'name':'Blue Tee'}],'message':'show order '+order})
    assert value['products'][0]['id']=='p1'
    assert value['message']=='show order o1'
    assert refs.expand({'product_id':'p1','order_id':'o1'})=={'product_id':product,'order_id':order}
    assert refs.expand({'product_id':'p99'})=={'product_id':'p99'}


def test_each_tool_has_its_own_required_argument_schema():
    refs=References();refs.compact({'id':'AB'*16})
    tools={'select_product':Tool(lambda **k:None,{'product_id':str,'quantity':int}),
           'update_draft':Tool(lambda **k:None,{'quantity':int,'address':str,'phone':str,'payment':str})}
    schema=decision_schema(tools,[],refs)
    variants=[row for row in schema['anyOf'] if row['properties']['kind'].get('enum')==['tool']]
    select=next(x for x in variants if x['properties']['tool']['enum']==['select_product'])
    args=select['properties']['arguments']
    assert set(args['required'])=={'product_id','quantity'}
    assert set(args['properties'])=={'product_id','quantity'}
    assert args['properties']['product_id']['enum']==['p1']
    assert not any(row['properties']['kind'].get('enum')==['final'] for row in schema['anyOf'])


def test_final_requires_real_observation_references():
    schema=decision_schema({},[{'id':0,'tool':'search','data':{'reply':'Verified'}}],References())
    final=next(row for row in schema['anyOf'] if row['properties']['kind']['enum']==['final'])
    assert final['properties']['observation_ids']['items']['enum']==[0]
    assert 'observation_ids' in final['required']



def test_native_tool_call_is_resolved_to_server_owned_id(monkeypatch):
    from langchain_core.messages import AIMessage
    from backend.app.infrastructure.integrations import agent_model
    sent=[]
    def request(messages,tools,**kw):
        sent.append((messages,tools))
        return AIMessage(content='',tool_calls=[{'name':'select_product','args':{'product_id':'p1','quantity':1},'id':'call_1'}])
    monkeypatch.setattr(agent_model,'invoke_tools',request)
    product='AB'*16
    model=agent_model.make_model('Choose products',{'message':'I want Blue Tee','products':[{'id':product,'name':'Blue Tee'}]},
       {'select_product':Tool(lambda **k:None,{'product_id':str,'quantity':int},'Choose product')})
    assert model({'observations':[]},8)=={'kind':'tool','tool':'select_product','arguments':{'product_id':product,'quantity':1}}
    assert sent[0][0][-1]=={'role':'user','content':'I want Blue Tee'}
    assert sent[0][1][0]['function']['name']=='select_product'


def test_structured_owner_decision_constrains_zero_argument_tools(monkeypatch):
    from backend.app.infrastructure.integrations import agent_model
    from backend.app.application.agent_runtime import run_agent
    sent=[]
    def request(messages,schema,**kw):
        sent.append(schema)
        return {'kind':'tool','tool':'read_records','arguments':{}}
    monkeypatch.setattr(agent_model,'invoke_json',request)
    tools={'read_records':Tool(lambda:{'reply':'Verified stock: 9'},{},terminal=True)}
    result=run_agent(agent_model.make_model('Read saved stock',{'request':'Show stock'},tools,structured=True),tools)
    assert result['reply']=='Verified stock: 9' and result['status']=='completed' and len(sent)==1
    arguments=sent[0]['anyOf'][0]['properties']['arguments']
    assert arguments['properties']=={} and arguments['additionalProperties'] is False
