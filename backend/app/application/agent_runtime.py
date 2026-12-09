"""Bounded LangGraph model -> tool -> observation loop.

Tools are registered by trusted server code. Model text cannot authorize a
mutation or become a factual final answer: final replies cite tool observations.
"""
from dataclasses import dataclass
import json
from time import monotonic
from typing import Callable, TypedDict
from langgraph.graph import StateGraph, START, END

@dataclass(frozen=True)
class Tool:
    call: Callable
    arguments: dict[str, type]
    description: str = ""
    terminal: bool = False
    available: Callable | None = None

class State(TypedDict, total=False):
    observations: list
    decision: dict
    calls: list
    steps: int
    result: dict


def run_agent(model, tools: dict[str, Tool], *, budget=8.0, max_steps=5):
    deadline=monotonic()+budget
    def stop(reason):return {"result":{"status":"handover","reason":reason,"reply":""}}
    def decide(state):
        if monotonic() >= deadline:return stop("deadline")
        if state["steps"] >= max_steps:return stop("step_limit")
        try:
            decision=model(state,max(0.05,deadline-monotonic()))
            if not isinstance(decision,dict):return stop("invalid_model_output")
        except Exception:return stop("model_unavailable")
        if monotonic() >= deadline:return stop("deadline")
        kind=decision.get("kind")
        if kind=="tool":return {"decision":decision,"steps":state["steps"]+1}
        if kind=="clarify":
            question=decision.get("question","")
            if not isinstance(question,str) or not 2<=len(question.strip())<=600:return stop("invalid_clarification")
            return {"result":{"status":"clarification","reply":question.strip()}}
        if kind=="final":
            ids=decision.get("observation_ids",[])
            if (not isinstance(ids,list) or not ids or len(ids)>5 or
                any(type(i) is not int or i<0 or i>=len(state["observations"]) for i in ids)):
                return stop("ungrounded_answer")
            rows=[state["observations"][i] for i in dict.fromkeys(ids)]
            if any(row.get("error") or not row.get("data",{}).get("reply") for row in rows):return stop("ungrounded_answer")
            return {"result":{"status":"completed","reply":"\n\n".join(row["data"]["reply"] for row in rows),"citations":ids}}
        return stop("model_handover" if kind=="handover" else "invalid_model_output")
    def execute(state):
        decision=state["decision"];name=decision.get("tool");args=decision.get("arguments",{})
        if isinstance(args,str):
            try:args=json.loads(args)
            except ValueError:args=None
        tool=tools.get(name) if isinstance(name,str) else None
        obs={"id":len(state["observations"]),"tool":name if tool else "unknown"}
        if not tool or (tool.available and not tool.available()) or not isinstance(args,dict) or set(args)!=set(tool.arguments) or any(type(args[k]) is not t for k,t in tool.arguments.items()):
            obs["error"]="Invalid tool arguments"
            return {"observations":state["observations"]+[obs]}
        obs['arguments']=args
        key=json.dumps([name,args],sort_keys=True,ensure_ascii=False)
        if key in state["calls"]:return stop("repeated_tool")
        if monotonic()>=deadline:return stop("deadline")
        try:
            data=tool.call(**args)
            if not isinstance(data,dict):raise ValueError()
            obs["data"]=data
        except Exception:
            obs["error"]="Tool unavailable; ask for clarification or hand over"
        update={"observations":state["observations"]+[obs],"calls":state["calls"]+[key]}
        if tool.terminal and not obs.get('error') and obs.get('data',{}).get('reply'):
            update['result']={'status':'clarification' if data.get('needs_clarification') else 'completed',
                              'reply':data['reply'],'citations':[obs['id']]}
        return update
    graph=StateGraph(State)
    graph.add_node("decide",decide);graph.add_node("tool",execute)
    graph.add_edge(START,"decide")
    graph.add_conditional_edges("decide",lambda state:END if state.get("result") else "tool")
    graph.add_conditional_edges("tool",lambda state:END if state.get("result") else "decide")
    end=graph.compile().invoke({"observations":[],"calls":[],"steps":0},config={"recursion_limit":max_steps*2+4})
    result=end.get("result",{"status":"handover","reason":"no_result","reply":""})
    result["trace"]=[{"tool":row["tool"],"status":"failed" if row.get("error") else "completed"} for row in end["observations"]]
    return result
