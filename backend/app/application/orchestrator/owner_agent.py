"""Model-selected read tools for enabled owner specialists; no mutation tools."""
import re
from time import monotonic
from bson import ObjectId
from ...core.config import get_settings
from ...infrastructure.integrations.agent_model import make_model
from ..agent_runtime import Tool,run_agent
from ..agents import customer_commerce,inventory_logistics
from ..services import order_service


def answer(db,owner_id,code,intent,message,history,*,model=None):
    started=monotonic()
    supplied_model=model is not None
    settings=get_settings()
    if model is None and (not settings.agentic_enabled or not settings.groq_api_key):return None
    agent={'inventory_logistics':inventory_logistics,'customer_commerce':customer_commerce}[code]
    receipts=[]
    def read_records():
        result=agent.handle(db,owner_id,intent,message)
        receipts.append(result)
        return {'reply':str(result)}
    def catalogue():
        owner=db.owners.find_one({'_id':ObjectId(owner_id) if ObjectId.is_valid(owner_id) else owner_id})
        if not owner or not owner.get('agent_settings',{}).get(code):raise ValueError('Agent disabled')
        if owner.get('demo') is not True:return order_service.list_products(owner)
        # Synthetic demo records use the older Mongo schema. Never combine owners.
        from decimal import Decimal
        rows=list(db.products.find({'owner_id':owner_id}))
        return [{'id':str(p['_id']),'name':str(p.get('name') or 'Unnamed product'),
                 'sku':str(p.get('sku') or ''),'price_cents':int(Decimal(str(p.get('price',0)))*100),
                 'stock_qty':int(p.get('stock_quantity') or 0)} for p in rows]
    def count_catalogue():
        rows=catalogue()
        return {'reply':f"Your store has {len(rows)} distinct products; {sum(p['stock_qty'] for p in rows)} stock units in total."}
    def price_extreme(highest):
        rows=catalogue()
        if not rows:return {'reply':'No products saved yet.'}
        value=(max if highest else min)(p['price_cents'] for p in rows)
        matches=[p for p in rows if p['price_cents']==value]
        return {'reply':('Most expensive' if highest else 'Least expensive')+' product'+('s (tied)' if len(matches)>1 else '')+':\n'+'\n'.join(f"{p['name']} ? PKR {p['price_cents']/100:,.2f}" for p in matches)}
    def lookup_product(query):
        owner=db.owners.find_one({'_id':ObjectId(owner_id)})
        if not owner or not owner.get('agent_settings',{}).get(code):raise ValueError()
        rows=[p for p in catalogue() if query.casefold() in (p['name']+' '+p['sku']+' '+p['id']).casefold()][:6]
        if not rows:return {'reply':'No matching saved product. Which product do you mean?'}
        return {'reply':'\n'.join(f"{p['name']}: PKR {p['price_cents']/100:,.2f}; stock {p['stock_qty']}" for p in rows)}
    def lookup_order(order_id):
        if not re.fullmatch(r'[A-Fa-f0-9]{16}',order_id):return {'reply':'Which saved order ID do you mean?'}
        owner=db.owners.find_one({'_id':ObjectId(owner_id)})
        if not owner or not owner.get('agent_settings',{}).get(code):raise ValueError()
        order=order_service.service_for_owner(owner).get_order(order_id.upper())
        return {'reply':f"Order {order['id']}: {order['status']}; total PKR {order['total_cents']/100:,.2f}; payment {order['payment_status']}."}
    tools={'read_records':Tool(read_records,{},'Read saved records for the requested domain. Use this for a general overview.',terminal=True)}
    if intent in ('products','stock'):tools['lookup_product']=Tool(lookup_product,{'query':str},'Read the specific named product instead of listing unrelated products.',terminal=True)
    if intent in ('products','stock'):
        tools.update({'count_catalogue':Tool(count_catalogue,{},'Count distinct products and total stock units.',terminal=True),
                      'highest_price':Tool(lambda:price_extreme(True),{},'Find most expensive products by unit price, including ties.',terminal=True),
                      'lowest_price':Tool(lambda:price_extreme(False),{},'Find cheapest products by unit price, including ties.',terminal=True)})
    if intent in ('orders','shipping'):tools['lookup_order']=Tool(lookup_order,{'order_id':str},'Read one exact saved order ID from the user or recent context. Never guess an order ID.',terminal=True)
    context={'request':message,'domain':intent,'recent_conversation':history[-3:]}
    if model is None and settings.llm_provider=='groq' and intent in ('products','stock'):
        from ...infrastructure.integrations.owner_catalogue_reasoner import answer_catalogue
        result=answer_catalogue(catalogue(),message,history,settings)
        result['generative_catalogue']=True
        return result
    result=run_agent(model or make_model('You are an owner business specialist. Select the appropriate read tools and inspect their observations. Ask one clarification if the product/order target is ambiguous. Honor negation and the current request over old history. Cite observations to finish. You cannot refund, confirm, ship, change price or message a customer.',context,tools,structured=True),tools,budget=settings.agent_owner_budget_seconds,max_steps=4)
    if result['status']=='completed' and intent=='orders' and receipts:
        # Preserve only IDs actually included in a cited original order overview.
        if result.get('citations')==[0] and result.get('reply')==str(receipts[0]):
            result['displayed_risk_order_ids']=getattr(receipts[0],'displayed_risk_order_ids',())
    if not supplied_model and settings.llm_provider=='groq' and result['status']=='completed':
        try:
            from ...infrastructure.integrations.owner_catalogue_reasoner import compose_records
            remaining=settings.agent_owner_budget_seconds-(monotonic()-started)
            if remaining<=0:raise TimeoutError()
            result['reply']=compose_records(message,result['reply'],settings,remaining)
            if monotonic()-started>settings.agent_owner_budget_seconds:raise TimeoutError()
            result['displayed_risk_order_ids']=tuple(oid for oid in result.get('displayed_risk_order_ids',()) if oid in result['reply'])
        except Exception:
            result={'status':'handover','reply':'','reason':'answer_generation_unavailable','trace':result.get('trace',[])}
    return result
