import pytest
import sqlite3
from backend.app.infrastructure.integrations.owner_catalogue_reasoner import query_snapshot,grounded_answer

PRODUCTS=[{'id':str(i),'sku':str(i),'name':f'Item {i}','price_cents':i*10000,'stock_qty':i} for i in range(1,13)]


def test_aggregates_cover_catalogue_beyond_display_limit():
    rows=query_snapshot(PRODUCTS,'SELECT COUNT(*) AS products, SUM(stock_qty) AS units, MAX(price_pkr) AS price FROM products')
    assert rows==[{'products':12,'units':78,'price':1200.0}]
    assert query_snapshot(PRODUCTS,'SELECT name FROM products WHERE price_pkr=(SELECT MAX(price_pkr) FROM products)')==[{'name':'Item 12'}]


@pytest.mark.parametrize('sql',["DELETE FROM products", "SELECT * FROM sqlite_master", "SELECT load_extension('anything')", "SELECT * FROM products; DELETE FROM products", "SELECT * FROM owners"])
def test_queries_cannot_write_or_access_other_data(sql):
    with pytest.raises((ValueError,sqlite3.Error)):query_snapshot(PRODUCTS,sql)
    assert len(query_snapshot(PRODUCTS,'SELECT id FROM products'))==12


def test_arbitrary_filter_and_calculation():
    assert query_snapshot(PRODUCTS,'SELECT SUM(stock_qty) AS units FROM products WHERE price_pkr<400')==[{'units':6}]


def test_model_wording_is_preserved_and_fabricated_numbers_rejected():
    rows=[{'name':'Jeans','price':4500}]
    assert grounded_answer('Jeans leads your catalogue at PKR 4,500.',rows,[0])=='Jeans leads your catalogue at PKR 4,500.'
    with pytest.raises(ValueError):grounded_answer('Jeans costs PKR 99.',rows,[0])
    with pytest.raises(ValueError):grounded_answer('Jeans costs PKR 4500.',rows,[])


def test_price_ties_and_empty_catalogue_are_not_silently_dropped():
    tied=[dict(PRODUCTS[-1],id='tie',name='Another expensive product'),PRODUCTS[-1]]
    assert len(query_snapshot(tied,'SELECT name FROM products WHERE price_pkr=(SELECT MAX(price_pkr) FROM products)'))==2
    assert query_snapshot([],'SELECT COUNT(*) AS products FROM products')==[{'products':0}]


def test_catalogue_inference_uses_shared_groq_adapter(monkeypatch):
    from types import SimpleNamespace
    from backend.app.infrastructure.integrations import owner_catalogue_reasoner as reasoner
    seen=[]
    config=SimpleNamespace(llm_provider='groq')
    def invoke(messages,schema,**kw):
        seen.append((messages,kw));return {'sql':'SELECT COUNT(*) FROM products'}
    monkeypatch.setattr(reasoner,'invoke_json',invoke)
    assert reasoner.infer(config,'system',{'question':'How many?'},{'type':'object'},2,30)['sql'].startswith('SELECT')
    assert seen[0][1]['settings'] is config and seen[0][1]['timeout']==2


def test_cloud_payload_omits_unrelated_history_and_contact_identifiers():
    from backend.app.infrastructure.integrations.owner_catalogue_reasoner import cloud_catalogue_payload
    data=cloud_catalogue_payload({'question':'Call +923001234567 or buyer@example.com',
        'owner_id':'private-owner','password':'private-password',
        'history':[{'request':'private order contact','reply':'private reply'},
                   {'request':'Most expensive product?','reply':'Jeans','catalogue_only':True}]})
    assert 'owner_id' not in data and 'password' not in data
    assert 'buyer@example.com' not in data['question'] and '923001234567' not in data['question']
    assert len(data['history'])==1 and data['history'][0]['reply']=='Jeans'




def test_model_observes_invalid_query_and_repairs_it_once(monkeypatch):
    from types import SimpleNamespace
    from backend.app.infrastructure.integrations import owner_catalogue_reasoner as reasoner
    calls=[]
    def infer(settings,system,data,schema,remaining,tokens):
        calls.append(data)
        if len(calls)==1:return {'sql':'SELECT missing_column FROM products'}
        if len(calls)==2:
            assert data.get('query_error') and data.get('previous_sql')=='SELECT missing_column FROM products'
            return {'sql':'SELECT COUNT(*) AS product_count FROM products'}
        return {'answer':'There are 12 products.'}
    monkeypatch.setattr(reasoner,'infer',infer)
    result=reasoner.answer_catalogue(PRODUCTS,'How many products?',[],SimpleNamespace(agent_owner_budget_seconds=5))
    assert result['status']=='completed' and result['reply']=='There are 12 products.'
    assert [row['status'] for row in result['trace']]==['failed','completed']


def test_invalid_queries_cannot_create_an_unbounded_repair_loop(monkeypatch):
    from types import SimpleNamespace
    from backend.app.infrastructure.integrations import owner_catalogue_reasoner as reasoner
    calls=[]
    monkeypatch.setattr(reasoner,'infer',lambda *a: calls.append(1) or {'sql':'DELETE FROM products'})
    result=reasoner.answer_catalogue(PRODUCTS,'Delete everything',[],SimpleNamespace(agent_owner_budget_seconds=5))
    assert result['status']=='handover' and len(calls)==2
