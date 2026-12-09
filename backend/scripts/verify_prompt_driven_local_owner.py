"""Real local inference checks with fictional catalogue data; no external APIs."""
import argparse,json,re,time
from pathlib import Path
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations.owner_catalogue_reasoner import answer_catalogue


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',default=None,help='Deprecated; use GROQ_MODEL in backend/.env')
    parser.add_argument('--wait-for-model',action='store_true')
    args=parser.parse_args()
    settings=get_settings()
    products=[{'id':'blue','sku':'BLUE','name':'Blue Cotton Tee','price_cents':150000,'stock_qty':10},
              {'id':'red','sku':'RED','name':'Red Cotton Tee','price_cents':180000,'stock_qty':5},
              {'id':'scarf','sku':'SCARF','name':'Printed Scarf','price_cents':90000,'stock_qty':3}]
    cases=[('stock','Show current stock',['Blue Cotton Tee','Red Cotton Tee','Printed Scarf'],[]),
           ('maximum','show me the most expensive product in my store',['Red Cotton Tee'],['Blue Cotton Tee','Printed Scarf']),
           ('count','show num of items in my store',[],['Cotton Tee']),
           ('minimum','Which product costs the least?',['Printed Scarf'],['Cotton Tee']),
           ('filter_total','List products below PKR 1600 and their combined stock.',['Blue Cotton Tee','Printed Scarf'],['Red Cotton Tee']),
           ('format','In one short sentence, which item has the highest price?',['Red Cotton Tee'],['Blue Cotton Tee','Printed Scarf'])]
    results=[];history=[]
    for name,question,required,excluded in cases:
        start=time.monotonic();result=answer_catalogue(products,question,history,settings);reply=result.get('reply','')
        passed=result['status']=='completed' and all(v in reply for v in required) and not any(v in reply for v in excluded)
        numbers={float(n.replace(',','')) for n in re.findall(r'\d[\d,]*(?:\.\d+)?',reply)}
        if name=='count':passed=passed and {3,18}.issubset(numbers)
        if name=='filter_total':passed=passed and 13 in numbers
        if name=='format':passed=passed and len([x for x in re.split(r'[.!?](?:\s|$)',reply) if x.strip()])<=1
        passed=passed and not re.search(r'no product listed|cannot determine|only product listed|not specified|impossible to determine',reply,re.I)
        row={'name':name,'question':question,'passed':bool(passed),'seconds':round(time.monotonic()-start,2),**result}
        results.append(row);print(('PASS ' if passed else 'FAIL ')+name+': '+json.dumps(reply),flush=True)
        history.append({'request':question,'reply':reply,'catalogue_only':True})
    output=Path('data/verification/local-owner-'+re.sub(r'[^A-Za-z0-9_-]','-',settings.groq_model)+'.json')
    output.write_text(json.dumps({'model':settings.groq_model,'actual_model':True,'provider':'groq','results':results},indent=2),encoding='utf-8')
    print(str(output),flush=True)
    return 0 if all(row['passed'] for row in results) else 1

if __name__=='__main__':raise SystemExit(main())
