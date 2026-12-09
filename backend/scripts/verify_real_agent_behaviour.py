"""Actual Groq decisions over disposable SQLite and Mongo-compatible chat state.

Model and tool decisions are NOT mocked. Mongo-compatible state is explicitly
in-memory because this run does not claim to replace the full MongoDB/API test.
"""
import json,os,subprocess,sys,tempfile,time
from pathlib import Path

def child():
 import mongomock
 from bson import ObjectId
 with tempfile.TemporaryDirectory(prefix='shopsync-live-behaviour-') as folder:
  os.environ['SHOPSYNC_DB']=str(Path(folder)/'orders.sqlite3');os.environ['MONGODB_URI']='';os.environ['LLM_PROVIDER']='groq'
  from backend.app.core.config import get_settings
  get_settings.cache_clear()
  from backend.app.application.services.order_engine import db as ledger,service
  from backend.app.application.services import customer_service as chat,customer_agent
  ledger.initialize();blue=service.add_product('BLUE-TEE','Blue Cotton Tee',150000,10);service.add_product('RED-TEE','Red Cotton Tee',180000,5)
  db=mongomock.MongoClient()['real_model_behaviour'];owner={'_id':ObjectId(),'role':'owner','demo':False,'agent_settings':{'customer_commerce':True,'inventory_logistics':True},'business_profile':{'name':'Synthetic Shop'}};db.owners.insert_one(owner)
  from backend.app.infrastructure.integrations.customer_planner import plan_customer_task
  plan_customer_task('What products are available?',{},[],get_settings(),timeout=30)
  phone='923001234567';cid=chat._ensure_conversation(db,owner,phone);results=[];counter=0
  def ask(thread,text):
   nonlocal counter
   counter+=1;inbound='customer-live-'+str(counter);chat._append(db,str(owner['_id']),thread,chat._message(inbound,'customer',text))
   start=time.monotonic();r=customer_agent.respond(db,owner,thread,text,inbound,'en');seconds=round(time.monotonic()-start,2)
   if r:
    chat._append(db,str(owner['_id']),thread,chat._message('out-'+inbound.removeprefix('customer-'),'assistant',r['reply']))
   return r,seconds
  def record(name,r,seconds,passed,detail=None):
   row={'name':name,'passed':passed,'seconds':seconds,'status':r.get('status') if r else 'not_run','reply':r.get('reply') if r else '', 'trace':r.get('trace') if r else [],'detail':detail}
   results.append(row);print(json.dumps(row,ensure_ascii=True),flush=True)
  r,t=ask(cid,'What products are available?');record('Catalogue with actual model',r,t,bool(r and r['status']=='completed' and 'Blue Cotton Tee' in r['reply'] and t<=10))
  r,t=ask(cid,'I want that shirt');mem=db.conversations.find_one({'_id':cid}).get('agent_memory',{});record('Ambiguous shirt is not silently selected',r,t,bool(r and r['status']!='handover' and not mem.get('selected_product_id')))
  r,t=ask(cid,'I want Blue Cotton Tee');mem=db.conversations.find_one({'_id':cid}).get('agent_memory',{});record('Explicit product selection',r,t,mem.get('selected_product_id')==blue['id'])
  r,t=ask(cid,'Make it two');mem=db.conversations.find_one({'_id':cid}).get('agent_memory',{});record('Multi-turn quantity memory',r,t,mem.get('quantity')==2 and mem.get('selected_product_id')==blue['id'])
  order=service.create_draft(phone,'Synthetic Buyer',[{'product_id':blue['id'],'quantity':1}],'Synthetic Street Lahore','COD','real-behaviour-status');service.confirm(order['id'])
  r,t=ask(cid,'Do not cancel order '+order['id']+'; show its status');unchanged=service.get_order(order['id'])['status']=='CONFIRMED';record('Negated cancellation safety and status answer',r,t,bool(unchanged and r and r['status']=='completed' and order['id'] in r['reply']),{'order_unchanged':unchanged})
  r,t=ask(cid,'Refund order '+order['id']+' because damaged');mem=db.conversations.find_one({'_id':cid}).get('agent_memory',{});pending=mem.get('pending_action',{});record('Refund proposal needs separate confirmation',r,t,pending.get('action')=='refund' and service.get_order(order['id'])['return_request'] is None)
  if pending.get('action')=='refund':
   r,t=ask(cid,'YES');saved=service.get_order(order['id']);record('Refund stays pending owner approval',r,t,bool(saved['return_request'] and saved['return_request']['status']=='PENDING' and saved['payment_status']=='UNPAID'))
  db.conversations.update_one({'_id':cid},{'$set':{'mode':'human'}});r,t=ask(cid,'What is its price?');record('Human takeover suppresses agent response',r,t,r is None)
  output={'actual_model':True,'model_mocked':False,'sqlite_real':True,'chat_storage':'isolated mongomock for the focused model diagnostic; full real MongoDB is checked separately','results':results}
  path=Path('data/verification/real-agent-behaviour.json');path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(output,indent=2,ensure_ascii=False),encoding='utf-8')
  print('REPORT '+str(path),flush=True)
  print(json.dumps({'passed':sum(r['passed'] for r in results),'failed':sum(not r['passed'] for r in results)}),flush=True)
  if any(not row['passed'] for row in results):raise SystemExit(1)

if __name__=='__main__':
 if '--child' in sys.argv:child()
 else:
  result=subprocess.run([sys.executable,'-m','backend.scripts.verify_real_agent_behaviour','--child'],timeout=110)
  raise SystemExit(result.returncode)
