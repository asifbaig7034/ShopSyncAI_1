"""One real local-model customer check with a disposable fictional ledger.

No WhatsApp, payment or courier request is made. Production records are never
read: environment changes and Mongo-compatible data are isolated in a child.
"""
import json,os,subprocess,sys,tempfile,time
from pathlib import Path


def child():
    import mongomock
    from bson import ObjectId
    with tempfile.TemporaryDirectory(prefix='shopsync-agent-check-') as folder:
        os.environ['SHOPSYNC_DB']=str(Path(folder)/'orders.sqlite3')
        os.environ['MONGODB_URI']=''
        os.environ['LLM_PROVIDER']='groq'
        from backend.app.core.config import get_settings
        get_settings.cache_clear()
        from backend.app.application.services.order_engine import db as ledger,service
        from backend.app.application.services import customer_service as chat,customer_agent
        ledger.initialize();service.add_product('TEE-01','Cotton Tee',150000,5)
        db=mongomock.MongoClient()['agent_check']
        owner={'_id':ObjectId(),'role':'owner','demo':False,'agent_settings':{'customer_commerce':True,'inventory_logistics':True},'business_profile':{}}
        db.owners.insert_one(owner);cid=chat._ensure_conversation(db,owner,'923001234567')
        start=time.monotonic()
        result=customer_agent.respond(db,owner,cid,'What products are available?','local-live-1','en')
        output={k:result.get(k) for k in ('status','reply','trace','reason')}
        output['seconds']=round(time.monotonic()-start,2)
        output['real_local_model']=True;output['fictional_data']=True
        print(json.dumps(output),flush=True)

if __name__=='__main__':
    if '--child' in sys.argv:child()
    else:
        try:
            result=subprocess.run([sys.executable,'-m','backend.scripts.verify_deadline_agent','--child'],capture_output=True,text=True,timeout=20)
            body=json.loads(result.stdout)
            folder=Path('data/verification');folder.mkdir(parents=True,exist_ok=True)
            (folder/'deadline-agent-runtime.json').write_text(json.dumps(body,indent=2),encoding='utf-8')
            print(json.dumps(body))
            raise SystemExit(0 if body['status']=='completed' and body['seconds']<=10 else 1)
        except (subprocess.TimeoutExpired,ValueError):
            print('Local inference check could not complete within its deadline.');raise SystemExit(1)
