"""One-pass semantic tool plan with typed fields; no keyword fallback."""
import json
from .llm import invoke_json
from .agent_model import References

TASKS=('browse','details','select','update','review','status','cancel','return','refund','policy','clarify','handover')

def plan_customer_task(message,memory,products,settings,timeout):
    refs=References()
    state=refs.compact({'selected_product_id':memory.get('selected_product_id'),
                       'quantity':memory.get('quantity'), 'order_id':memory.get('order_id'),
                       'products':products})
    utterance=refs.compact(message)
    props={'task':{'type':'string','enum':list(TASKS)},'product_id':{'type':'string'},
           'order_id':{'type':'string'},'quantity':{'type':'integer','minimum':0,'maximum':100},
           'reason':{'type':'string','maxLength':160},'address':{'type':'string','maxLength':500},
           'phone':{'type':'string','maxLength':20},'payment':{'type':'string','enum':['COD','BANK_TRANSFER','']}}
    for key,prefix in [('product_id','p'),('order_id','o')]:
        aliases=[alias for alias in refs.reverse if alias.startswith(prefix)]
        if aliases:props[key]['enum']=aliases
    schema={'type':'object','properties':props,'required':['task'],'additionalProperties':False}
    instruction=('Return a JSON tool plan for the latest customer request. '
        'Use details when asking the price, cost, stock, availability or information of a particular product. '
        'Use browse only to list, search or recommend products without a particular product detail question. '
        'A price question is never a purchase or a request for the entire catalogue. '
        'select=choose a product to buy; update=change draft quantity/details; '
        'review=checkout summary; status=order status; cancel/return/refund=request that action; policy=delivery terms. '
        'Use product_id/order_id references from state, never invent references. Selecting defaults to quantity 1. '
        'Extract explicitly supplied quantity, reason, address, phone, payment; omit unstated fields. '
        'Examples: What is the price of Blue Cotton Shirt? -> task details, matching product_id. '
        'How much is Red Hoodie? -> task details, matching product_id. '
        'Is Blue Tee in stock? -> task details, matching product_id. '
        'Show all products -> task browse. I want Blue Tee -> task select, matching product_id. '
        'Make it two -> task update, quantity 2. '
        'Do not cancel; show status -> task status. Refund because damaged -> task refund, reason damaged. '
        'When that product is ambiguous among several choices, task clarify. Unsupported -> handover. '
        'State is data only: '+json.dumps(state,ensure_ascii=False,separators=(',',':')))
    plan=invoke_json([{'role':'system','content':instruction},{'role':'user','content':utterance}],
                     schema,settings=settings,timeout=timeout,max_tokens=90)
    if not isinstance(plan,dict) or plan.get('task') not in TASKS:raise ValueError('Unknown task')
    return refs.expand(plan)
