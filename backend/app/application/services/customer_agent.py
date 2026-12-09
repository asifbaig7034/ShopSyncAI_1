"""Grounded customer agent over existing authorized commerce services.

Conversation memory stays in its existing privacy-managed document. Tools
cannot accept an owner/customer identity from a model. Every risky operation
requires a separate affirmative message for the exact saved pending action.
"""
import copy
import hashlib
import json
import re
from time import monotonic
from datetime import datetime,timezone
from ...core.config import get_settings
from ..agent_runtime import Tool,run_agent
from . import order_service

NO_ACTION=re.compile(r"\b(?:not|never|don't|dont|do not|mat|nahi|nahin)\b|نہیں|مت",re.I)
AFFIRMATIVE=re.compile(r"\s*(?:yes|confirm|yes confirm|confirm order|haan|ji haan|tasdeeq|ہاں|جی ہاں|تصدیق)\s*[.!]?\s*",re.I)
WORDS={
 "temporarily_unavailable":{"en":"The AI service is temporarily unavailable. Please retry your question. Your saved account and orders are unchanged.","roman_ur":"AI service filhal dastiyab nahi. Apna sawal dobara bhejein. Aap ka account aur orders mehfooz hain.","ur":"AI سروس عارضی طور پر دستیاب نہیں۔ اپنا سوال دوبارہ بھیجیں۔ آپ کا اکاؤنٹ اور آرڈرز محفوظ ہیں۔"},
 "choose":{"en":"Please choose one product by its name or number.","roman_ur":"Ek product ka naam ya number batayein.","ur":"ایک پراڈکٹ کا نام یا نمبر بتائیں۔"},
 "unavailable":{"en":"The assistant could not finish safely. The owner can help; previously saved records are preserved.","roman_ur":"Assistant yeh kaam mukammal nahi kar saka. Owner madad karega; saved orders mehfooz hain.","ur":"اسسٹنٹ یہ کام مکمل نہیں کر سکا۔ مالک مدد کرے گا؛ محفوظ آرڈرز برقرار ہیں۔"},
 "no_action":{"en":"No order action was performed. Please specify the order to check its status.","roman_ur":"Order par koi action nahi hua. Status ke liye order batayein.","ur":"آرڈر پر کوئی کارروائی نہیں ہوئی۔ اسٹیٹس کے لیے آرڈر بتائیں۔"},
 "confirm":{"en":"Review this summary. Reply YES in a new message to confirm this exact action.","roman_ur":"Yeh details check karein. Isi action ki tasdeeq ke liye naye message mein YES bhejein.","ur":"یہ تفصیل دیکھیں۔ اسی کارروائی کی تصدیق کے لیے نئے پیغام میں YES بھیجیں۔"}}


def _phrase(key,lang):return WORDS[key].get(lang,WORDS[key]["en"])
def _key(text):return " ".join(str(text).casefold().split())
def _quantity_explicit(text,quantity):
    words={1:("one","ek","aik","ایک"),2:("two","do","دو"),3:("three","teen","تین"),4:("four","char","چار"),5:("five","paanch","پانچ")}
    return bool(re.search(r"(?<![\w])"+str(quantity)+r"(?![\w])",text) or any(re.search(r"(?<!\w)"+re.escape(w)+r"(?!\w)",text,re.I) for w in words.get(quantity,())))


def respond(db,owner,cid,text,inbound_id,language,*,session=None,model=None,external_id=None):
    from . import customer_service as chat
    from . import storefront_order_actions as actions,storefront_browser_checkout as browser
    settings=get_settings()
    started=monotonic()
    if model is None and (not settings.agentic_enabled or not settings.groq_api_key):return None
    owner_id=str(owner["_id"])
    with chat._lock_for(cid):
        doc=db.conversations.find_one({"_id":cid,"owner_id":owner_id})
        if not doc or doc.get("mode")!="bot" or not owner.get("agent_settings",{}).get("customer_commerce",False):return None
        if db.customer_erasure_tombstones.find_one({"_id":cid,"owner_id":owner_id}):return None
        if session and (session.get("owner_id")!=owner_id or session.get("customer_id")!=doc["customer_id"]):return None
        if session and str(session.get("customer_id","")).startswith("shop-") and not db.storefront_customers.find_one({"owner_id":owner_id,"customer_id":session["customer_id"]}):return None
        saved=doc.get("agent_memory") or {}
        fingerprint=hashlib.sha256(text.encode()).hexdigest()
        if saved.get("last_inbound")==inbound_id:
            if saved.get("last_hash")!=fingerprint:return {"status":"handover","reply":_phrase("unavailable",language),"reason":"request_conflict"}
            return saved.get("last_result")
        memory=copy.deepcopy(saved)
        staged_pending={}
        # Never retain a previous model context or arbitrary tool arguments.
        for key in ("last_result","last_inbound","last_hash"):memory.pop(key,None)
        if not AFFIRMATIVE.fullmatch(text):memory.pop('pending_action',None)
        products=order_service.list_products(owner)
        catalog={p["id"]:p for p in products if p.get("active",1)}
        channel=doc.get("channel","demo")
        phone=doc["customer_id"] if re.fullmatch(r"[0-9]{8,15}",doc["customer_id"]) and channel in ("whatsapp","demo") else None
        lang=language if language in ("en","ur","roman_ur") else "en"
        mutation_key=inbound_id if channel=='whatsapp' else 'agent:'+hashlib.sha256((cid+':'+inbound_id).encode()).hexdigest()

        def validate_write():
            nonlocal owner
            current=db.owners.find_one({'_id':owner['_id'],'role':'owner','demo':False})
            current_doc=db.conversations.find_one({'_id':cid,'owner_id':owner_id,'mode':'bot'})
            if not current or not current_doc or not current.get('agent_settings',{}).get('customer_commerce'):raise ValueError()
            if channel=='whatsapp':
                connection=db.integration_connections.find_one({'owner_id':owner_id,'channel':'whatsapp','status':'meta_read_verified','phone_number_id':doc.get('phone_number_id')})
                if not connection or chat._connection_fingerprint(connection)!=doc.get('connection_fingerprint') or not chat._can_reply(current_doc):raise ValueError()
                if not external_id or chat._message_id(cid,external_id,'customer')!=inbound_id:raise ValueError()
                if not any(m.get('id')==inbound_id and m.get('delivery_status')=='received' for m in current_doc.get('messages',[])):raise ValueError()
            owner=current

        def lines(rows):
            return "\n".join(f"{i+1}. {p['name']} - PKR {p['price_cents']/100:,.2f}; "+({"en":"stock","ur":"اسٹاک","roman_ur":"stock"}[lang])+f" {p['stock_qty']}" for i,p in enumerate(rows))
        def search_catalogue(query):
            terms=re.findall(r"[^\W_]+",query.casefold())
            matches=[p for p in catalog.values() if not terms or all(t in _key(p['name']+" "+p['sku']) for t in terms)]
            rows=matches[:8]
            if not rows or not any(p['stock_qty']>0 for p in rows):
                alternatives=[p for p in catalog.values() if p['stock_qty']>0 and p not in rows][:5]
                rows+=alternatives
            memory['candidates']=[p['id'] for p in rows]
            title={"en":"Current catalogue:","roman_ur":"Filhal dastiyab catalogue:","ur":"موجودہ کیٹلاگ:"}[lang]
            return {"products":[{k:p[k] for k in ('id','sku','name','price_cents','stock_qty')} for p in rows],"reply":title+"\n"+lines(rows) if rows else _phrase('choose',lang)}
        def product_details(product_id):
            p=catalog.get(product_id)
            if not p:return {"reply":_phrase('choose',lang),"needs_clarification":True}
            memory['candidates']=[product_id] if not memory.get('candidates') else memory['candidates']
            return {"product":{k:p[k] for k in ('id','sku','name','price_cents','stock_qty')},"reply":lines([p])}
        def draft_reply():
            p=catalog.get(memory.get('selected_product_id'))
            if not p:return {"reply":_phrase('choose',lang),"needs_clarification":True}
            q=memory.get('quantity',1)
            return {"reply":f"{p['name']}: {q} x PKR {p['price_cents']/100:,.2f} = PKR {q*p['price_cents']/100:,.2f}. "+({"en":"Draft only; not confirmed.","roman_ur":"Sirf draft hai; confirm nahi hua.","ur":"صرف مسودہ ہے؛ تصدیق نہیں ہوئی۔"}[lang])}
        def select_product(product_id,quantity):
            if NO_ACTION.search(text):return {"reply":_phrase('no_action',lang)}
            p=catalog.get(product_id);candidates=memory.get('candidates',[])
            ordinal=next((i for i,words in enumerate([('first','pehla','پہلا'),('second','doosra','دوسرا'),('third','teesra','تیسرا')]) if any(re.search(r"(?<!\w)"+re.escape(w)+r"(?!\w)",text,re.I) for w in words)),None)
            named=bool(p and any(_key(value) in _key(text) for value in (p['name'],p['sku'],p['id'])))
            pointed=bool((len(candidates)==1 and product_id in candidates) or (ordinal is not None and ordinal<len(candidates) and candidates[ordinal]==product_id))
            if not p or not (named or pointed or memory.get('selected_product_id')==product_id):return {"reply":_phrase('choose',lang),"needs_clarification":True}
            if not 1<=quantity<=100 or (quantity!=1 and not _quantity_explicit(text,quantity)):return {"reply":_phrase('choose',lang),"needs_clarification":True}
            if p['stock_qty']<quantity:return {"reply":({"en":"That quantity is unavailable. Choose another product or quantity.","roman_ur":"Itna stock nahi hai. Doosra product ya quantity chunein.","ur":"اتنا اسٹاک دستیاب نہیں۔ دوسری پراڈکٹ یا مقدار منتخب کریں۔"}[lang])+"\n"+lines([x for x in catalog.values() if x['stock_qty']>0][:5])}
            memory.update(selected_product_id=product_id,quantity=quantity)
            memory.pop('pending_action',None)
            return draft_reply()
        def update_draft(quantity,address,phone,payment):
            if NO_ACTION.search(text):return {"reply":_phrase('no_action',lang)}
            if not memory.get('selected_product_id'):return {"reply":_phrase('choose',lang),"needs_clarification":True}
            changes={}
            if quantity:
                if not 1<=quantity<=100 or not _quantity_explicit(text,quantity):raise ValueError()
                if catalog[memory['selected_product_id']]['stock_qty']<quantity:raise ValueError()
                changes['quantity']=quantity
            if address:
                if not 5<=len(address)<=500 or _key(address) not in _key(text) or '|' in address:raise ValueError()
                changes['address']=address
            if phone:
                digits=re.sub(r'\D','',phone)
                if not re.fullmatch(r'[0-9]{8,15}',digits) or digits not in re.sub(r'\D','',text):raise ValueError()
                changes['phone']=digits
            if payment:
                if payment not in ('COD','BANK_TRANSFER'):raise ValueError()
                if payment=='COD' and not re.search(r'\b(?:cod|cash|delivery|cash_on_delivery)\b|نقد',text,re.I):raise ValueError()
                if payment=='BANK_TRANSFER' and not re.search(r'\bbank\b|بینک',text,re.I):raise ValueError()
                changes['payment']=payment
            if changes:
                memory.update(changes);memory.pop('pending_action',None)
            return draft_reply()
        def policy():
            profile=owner.get('business_profile') or {}
            delivery=profile.get('delivery_policy') or 'Delivery details need owner confirmation.'
            return {"reply":str(delivery)[:1200],"return_policy":order_service.owner_order_policy(owner)['return_policy']}
        def authorized_order(order_id):
            oid=order_id.upper() or memory.get('order_id','')
            if session:
                _,order=actions._owned_order(db,owner,session,oid)
            elif phone:
                order=order_service.service_for_owner(owner).get_order(oid,requester_phone=phone)
                if channel=='whatsapp' and order['channel']!='whatsapp':raise ValueError()
            else:raise ValueError()
            memory['order_id']=oid
            return order
        def get_order(order_id):
            order=authorized_order(order_id)
            return {"reply":f"Order {order['id']}: {order['status']}; payment: {order['payment_status']}.","status":order['status']}
        def review_order():
            if NO_ACTION.search(text):return {"reply":_phrase('no_action',lang)}
            validate_write()
            p=catalog.get(memory.get('selected_product_id'));q=memory.get('quantity',0)
            missing=[name for name,value in [('product',p),('quantity',q),('delivery address',memory.get('address')),('payment method',memory.get('payment')),('contact phone',phone or memory.get('phone'))] if not value]
            if missing:return {"reply":({'en':'Please provide: ','roman_ur':'Yeh details batayein: ','ur':'یہ تفصیل بتائیں: '}[lang])+', '.join(missing),"needs_clarification":True}
            existing=memory.get('quoted_order_id')
            quote_fingerprint=hashlib.sha256(json.dumps([p['id'],q,memory['address'],memory['payment'],phone or memory.get('phone')]).encode()).hexdigest()
            if existing and memory.get('quote_fingerprint')==quote_fingerprint:
                order=authorized_order(existing)
            elif session:
                result=browser.create_draft(db,session,[{'product_id':p['id'],'quantity':q}],phone or memory['phone'],memory['address'],'cash_on_delivery' if memory['payment']=='COD' else 'bank_transfer',mutation_key)
                order=order_service.service_for_owner(owner).get_order(result['order']['id'])
            elif channel in ('demo','whatsapp') and phone:
                command=f"ORDER {p['sku']} {q} | {memory['address']} | {memory['payment']}"
                if channel=='whatsapp':
                    outcome=order_service.process_live_customer_command(owner,mutation_key,phone,command,language=lang)
                    if not outcome.created_order_id:raise ValueError()
                    order=order_service.service_for_owner(owner).get_order(outcome.created_order_id,requester_phone=phone)
                    from .order_engine.whatsapp_outbox import register_verified_order
                    register_verified_order(db,owner,order['id'],recipient=phone,phone_number_id=doc['phone_number_id'],external_id=external_id)
                else:
                    raw=order_service.process_customer_command(owner,mutation_key,phone,command)
                    match=re.search(r'Draft ([A-F0-9]{16})',raw)
                    if not match:raise ValueError()
                    order=order_service.service_for_owner(owner).get_order(match.group(1),requester_phone=phone)
            else:raise ValueError()
            memory.update(order_id=order['id'],quoted_order_id=order['id'],quote_fingerprint=quote_fingerprint)
            staged_pending['value']={'action':'confirm','order_id':order['id'],'origin_inbound':inbound_id}
            reply=order_service._live_summary(order,lang)
            return {"reply":reply+'\n'+_phrase('confirm',lang),"order_id":order['id']}
        def propose_order_action(action,order_id,reason):
            if NO_ACTION.search(text):return {"reply":_phrase('no_action',lang)}
            if action not in ('cancel','return','refund'):raise ValueError()
            order=authorized_order(order_id)
            if action=='cancel' and (order['status'] not in ('DRAFT','RISK_HOLD','CONFIRMED') or order.get('shipped_at')):return {"reply":"This order cannot be cancelled because it is no longer eligible."}
            if action in ('return','refund') and (not reason.strip() or _key(reason) not in _key(text)):return {"reply":"Please provide the reason for your return or refund request.","needs_clarification":True}
            staged_pending['value']={'action':action,'order_id':order['id'],'reason':reason[:500],'origin_inbound':inbound_id}
            return {"reply":f"{action.title()} request for order {order['id']}. "+_phrase('confirm',lang)}
        def apply_pending():
            validate_write()
            pending=memory.get('pending_action')
            if not pending or pending['origin_inbound']==inbound_id or not AFFIRMATIVE.fullmatch(text):raise ValueError()
            published=db.conversations.find_one({'_id':cid,'owner_id':owner_id,'mode':'bot'})
            message=next((m for m in (published or {}).get('messages',[]) if m.get('id')==pending.get('reply_id') and m.get('role')=='assistant'),None)
            if not message or hashlib.sha256(message['text'].encode()).hexdigest()!=pending.get('summary_hash'):raise ValueError()
            if channel=='whatsapp' and message.get('delivery_status') not in ('accepted','sent','delivered','read'):raise ValueError()
            if datetime.now(timezone.utc).timestamp()-pending.get('created_at',0)>900:raise ValueError()
            oid=pending['order_id'];action=pending['action'];order=authorized_order(oid)
            if session:
                if action=='confirm':out=browser.confirm(db,session,oid)['order']
                elif action=='cancel':out=actions.cancel_order(db,session,oid)
                else:out=actions.request_return(db,session,oid,action.upper(),pending['reason'])
            elif phone and channel in ('demo','whatsapp'):
                command=f"{action.upper()} {oid}"+(' '+pending['reason'] if action in ('refund','return') else '')
                if channel=='whatsapp':order_service.process_live_customer_command(owner,mutation_key,phone,command,language=lang)
                else:order_service.process_customer_command(owner,mutation_key,phone,command)
                out=authorized_order(oid)
            else:raise ValueError()
            memory.pop('pending_action',None)
            request=out.get('return_request') or {}
            note=f"Order {oid}: {out['status']}."
            if request:note+=f" {request['kind']} request: {request['status']}. No refund is issued by this chat."
            if out['status']=='RISK_HOLD':note+=' Awaiting owner approval; no sale has been created.'
            return {"reply":note,"needs_owner_review":out['status']=='RISK_HOLD' or request.get('status')=='PENDING'}
        tools={
            'search_catalogue':Tool(search_catalogue,{'query':str},'Browse products only. Do not use for choosing a known product or changing quantity.'),
            'product_details':Tool(product_details,{'product_id':str},'Read details for an actual product ID from catalogue/memory.'),
            'select_product':Tool(select_product,{'product_id':str,'quantity':int},'Customer wants a known product: select its context reference. Default quantity 1. Do not search again.'),
            'update_draft':Tool(update_draft,{'quantity':int,'address':str,'phone':str,'payment':str},'Change draft quantity/details: Make it two means quantity 2. Use 0 or empty strings to keep other fields.'),
            'review_order':Tool(review_order,{},'Collect missing details or save a draft and show complete quote before confirmation. Never places a sale.',terminal=True),
            'delivery_policy':Tool(policy,{},'Read business delivery and return policies.'),
            'get_order':Tool(get_order,{'order_id':str},'Read only a customer-owned order; empty ID uses saved order reference.'),
            'propose_order_action':Tool(propose_order_action,{'action':str,'order_id':str,'reason':str},'Propose cancel/return/refund for an authorized order. Does not execute; needs a new YES message.',terminal=True),
            'apply_pending':Tool(apply_pending,{},'Execute exact saved pending action ONLY when this new customer message is YES/CONFIRM. Existing risk/refund owner approvals remain mandatory.')}
        from dataclasses import replace
        def available_tool(name):
            if name=='apply_pending':return False
            if name=='select_product':return bool(memory.get('candidates') or any(_key(p['name']) in _key(text) or _key(p['sku']) in _key(text) for p in catalog.values()))
            if name=='product_details':return bool(catalog)
            if name in ('update_draft','review_order'):return bool(memory.get('selected_product_id'))
            if name in ('get_order','propose_order_action'):return bool(memory.get('order_id') or re.search(r'(?<![A-Za-z0-9])[A-Fa-f0-9]{16}(?![A-Za-z0-9])',text))
            return True
        tools={name:replace(tool,available=lambda name=name:available_tool(name),
                           terminal=tool.terminal or name in ('search_catalogue','select_product','update_draft','product_details','get_order','delivery_policy'))
               for name,tool in tools.items()}
        # Fast explicit confirmation is a server protocol, not model authorization.
        if doc.get('provider')=='whapi':
            tools={k:v for k,v in tools.items() if k in ('search_catalogue','product_details','delivery_policy')}
        if AFFIRMATIVE.fullmatch(text) and memory.get('pending_action') and doc.get('provider')!='whapi':
            try:result={'status':'completed',**apply_pending(),'trace':[{'tool':'apply_pending','status':'completed'}]}
            except Exception:result={'status':'handover','reply':_phrase('unavailable',lang),'reason':'confirmation_failed'}
        else:
            public_memory={k:v for k,v in memory.items() if k in ('selected_product_id','quantity','order_id')}
            named_products=[p for p in catalog.values() if any(
                value and _key(value) in _key(text) for value in (p['name'],p['sku'],p['id']))]
            contextual_products=[p for p in catalog.values() if p['id'] in memory.get('candidates',[])
                                 or p['id']==memory.get('selected_product_id')]
            # Explicit references take priority over an older displayed catalogue.
            relevant={p['id']:p for p in named_products+contextual_products}
            known=[{'id':p['id'],'name':p['name']} for p in relevant.values()][:8]
            context={'message':text,'language':lang,'memory':public_memory,'products':known,
                     'draft_fields_present':{k:bool(memory.get(k)) for k in ('address','phone','payment')},
                     'pending_action':(memory.get('pending_action') or {}).get('action')}
            if model is not None:
                result=run_agent(model,tools,budget=max(.1,settings.agent_customer_budget_seconds-(monotonic()-started)),max_steps=4)
            else:
                from ...infrastructure.integrations.customer_planner import plan_customer_task
                tasks={'browse':'search_catalogue','details':'product_details','select':'select_product',
                       'update':'update_draft','review':'review_order','status':'get_order',
                       'cancel':'propose_order_action','return':'propose_order_action','refund':'propose_order_action',
                       'policy':'delivery_policy'}
                def plan_step(state,remaining):
                    if state['observations']:
                        return {'kind':'handover'}
                    plan=plan_customer_task(text,memory,known,settings,timeout=remaining)
                    task=plan['task']
                    if task=='clarify':return {'kind':'clarify','question':_phrase('choose',lang)}
                    if task=='handover':return {'kind':'handover'}
                    name=tasks[task]
                    args={k:plan.get(k,0 if t is int else '') for k,t in tools[name].arguments.items()}
                    if name=='select_product' and (not tools[name].available() or not plan.get('product_id') and not known):
                        browse=tools['search_catalogue']
                        def choices(query):
                            data=browse.call(query)
                            data['reply']+='\n'+_phrase('choose',lang)
                            data['needs_clarification']=True
                            return data
                        tools['search_catalogue']=replace(browse,call=choices)
                        return {'kind':'tool','tool':'search_catalogue','arguments':{'query':''}}
                    if name in ('get_order','propose_order_action') and not tools[name].available():
                        return {'kind':'clarify','question':'Which order number should I use?'}
                    if name=='select_product':
                        args['quantity']=plan.get('quantity',1)
                        if not args['product_id']:
                            exact=[p['id'] for p in catalog.values() if _key(p['name']) in _key(text) or _key(p['sku']) in _key(text)]
                            if len(exact)==1:args['product_id']=exact[0]
                    if name=='product_details' and not args['product_id']:
                        if len(named_products)==1:
                            args['product_id']=named_products[0]['id']
                        elif named_products:
                            return {'kind':'clarify','question':_phrase('choose',lang)}
                        elif memory.get('selected_product_id'):
                            args['product_id']=memory['selected_product_id']
                        elif len(memory.get('candidates',[]))==1:
                            args['product_id']=memory['candidates'][0]
                        else:
                            return {'kind':'clarify','question':_phrase('choose',lang)}
                    if name in ('get_order','propose_order_action') and not args['order_id']:
                        supplied=re.findall(r'(?<![A-Za-z0-9])[A-Fa-f0-9]{16}(?![A-Za-z0-9])',text)
                        if len(set(supplied))==1:args['order_id']=supplied[0].upper()
                    if name=='propose_order_action':args['action']=task
                    return {'kind':'tool','tool':name,'arguments':args}
                result=run_agent(plan_step,tools,budget=max(.1,settings.agent_customer_budget_seconds-(monotonic()-started)),max_steps=2)
        if staged_pending and result['status']=='completed':
            pending=staged_pending['value']
            pending.update(reply_id='out-'+inbound_id.removeprefix('customer-'),
                           summary_hash=hashlib.sha256(result['reply'].encode()).hexdigest(),
                           created_at=datetime.now(timezone.utc).timestamp())
            memory['pending_action']=pending
        if result['status']=='handover':
            result['reply']=(_phrase('temporarily_unavailable',lang) if result.get('reason') in ('model_unavailable','deadline') else _phrase('unavailable',lang))
            memory.pop('pending_action',None)
        memory.update(last_inbound=inbound_id,last_hash=fingerprint,last_result=result)
        db.conversations.update_one({'_id':cid,'owner_id':owner_id,'mode':'bot'}, {'$set':{'agent_memory':memory,'ai_mode':'agentic','agent_trace':result.get('trace',[]),'agent_status':result['status'],'updated_at':datetime.now(timezone.utc)}})
        return result
