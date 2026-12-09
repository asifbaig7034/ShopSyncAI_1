"""UC-2 Owner request routing, specialist answers and reviewed action proposals.

The two available specialist handlers answer read-only questions. Explicit
business-action requests may create typed proposals for a *separate* owner
decision; the replayable LangGraph nodes never ship, change price or refund.
"""

from __future__ import annotations

import re
from time import monotonic, perf_counter
from typing import Any, TypedDict

from bson import ObjectId
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from ..agents import customer_commerce, inventory_logistics
from ..services.approval_service import queue_owner_approval
from ..services.audit_service import record_uc2_audit
from ..services import order_service
from .clarification import clear_pending, get_or_create_session, message_with_context, save_pending
from .conversation_list import record_conversation_activity
from .history import record_run
from .intent_router import detect_intents, requested_actions, sensitive_action, validated_intents
from .response_builder import build_reply
from ...infrastructure.integrations.llm import classify_owner_request

_HANDLERS = {
    "products": inventory_logistics,
    "stock": inventory_logistics,
    "shipping": inventory_logistics,
    "orders": customer_commerce,
}


def _owner_record(db, owner_id: str) -> dict | None:
    primary_key = ObjectId(owner_id) if ObjectId.is_valid(owner_id) else owner_id
    return db.owners.find_one({"_id": primary_key})


def _llm_warning(status: str) -> str | None:
    return {
        "unconfigured": "LLM is not configured. Local demo rules were used; this does not complete the SRS LLM requirement.",
        "failed": "LLM failed or was rejected. Transient failures may be retried once when time permits; local demo rules were used instead.",
        "blocked": "LLM was not called because this request may contain private data. Local demo rules were used.",
    }.get(status)


_ORDER_ID = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{16}(?![A-Za-z0-9])")
_PRODUCT_ID = re.compile(r"(?<![A-Za-z0-9])(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{16})(?![A-Za-z0-9])")
_REFUND_COMMAND = re.compile(r"\s*(?:please\s+)?refund\s+order\s+([0-9a-fA-F]{16})\s*(?:and\s+show\s+status)?\s*[.!]?\s*", re.I)
_DEMO_REFUND_COMMAND = re.compile(r"\s*(?:please\s+)?refund\s+order\s+([A-Za-z0-9-]{1,64})\s*(?:and\s+show\s+status)?\s*[.!]?\s*", re.I)
_SHIP_COMMAND = re.compile(r"\s*(?:please\s+)?ship\s+order\s+([0-9a-fA-F]{16})\s*[.!]?\s*", re.I)
_PRICE_COMMAND = re.compile(
    r"\s*(?:please\s+)?(?:set|change|update)\s+(?:the\s+)?price\s+"
    r"(?:of\s+)?(?:product\s+)?([0-9a-fA-F]{16}|[0-9a-fA-F]{32})\s+"
    r"to\s+PKR\s+((?:\d{1,7}|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?)\s*[.!]?\s*", re.I,
)


def _real_order_for_action(owner: dict, message: str) -> dict | None:
    """Never resolve a target by name, substring, Mongo fixture or LLM output."""
    candidates = {match.upper() for match in _ORDER_ID.findall(message)}
    if len(candidates) != 1:
        return None
    try:
        return order_service.service_for_owner(owner).get_order(candidates.pop())
    except order_service.OrderError as error:
        if error.status == 404:
            return None
        raise


def _order_changes(order: dict) -> dict:
    request = order.get("return_request") or {}
    return {
        "order_id": order["id"],
        "expected_status": order["status"],
        "expected_payment_status": order["payment_status"],
        "expected_payment_method": order["payment_method"],
        "expected_total_cents": order["total_cents"],
        "expected_return_request_id": request.get("id"),
        "expected_return_request_status": request.get("status"),
    }


def _proposed_action(db, owner: dict, owner_id: str, action: str, message: str) -> tuple[str | None, dict | None]:
    """Bind a strict command to immutable identifiers and current ledger facts."""
    if action == "refund":
        if owner.get("demo") is not False:
            # Synthetic UC-2 fixtures cannot become executable UC-4 actions.
            if _DEMO_REFUND_COMMAND.fullmatch(message) is None:
                return None, None
            return _refund_target(db, owner, owner_id, message), None
        if _REFUND_COMMAND.fullmatch(message) is None:
            return None, None
        order = _real_order_for_action(owner, message)
        if not order or order["status"] not in {"CONFIRMED", "SHIPPED"}:
            return None, None
        if (order["payment_method"] == "SAFEPAY_SANDBOX"
                and order["payment_status"] != "PAID_SAFEPAY_TEST") or (
                order["payment_method"] == "SANDBOX_CARD" and order["payment_status"] != "PAID_SANDBOX"):
            return None, None
        existing = order.get("return_request")
        if existing and (existing["kind"] != "REFUND" or existing["status"] != "PENDING"):
            return None, None
        return order["id"], _order_changes(order)
    if owner.get("demo") is not False:
        return None, None
    if action == "ship":
        command = _SHIP_COMMAND.fullmatch(message)
        if command is None:
            return None, None
        order = _real_order_for_action(owner, message)
        if not order or order["status"] != "CONFIRMED":
            return None, None
        if (order["payment_method"] == "SAFEPAY_SANDBOX"
                and order["payment_status"] != "PAID_SAFEPAY_TEST") or (
                order["payment_method"] == "SANDBOX_CARD" and order["payment_status"] != "PAID_SANDBOX"):
            return None, None
        return order["id"], _order_changes(order)
    if action == "price_change":
        command = _PRICE_COMMAND.fullmatch(message)
        if command is None:
            return None, None
        product_id = command.group(1).upper()
        # Requiring one exact product ID and the approved PKR amount avoids
        # interpreting arbitrary numbers in free-form owner chat.
        if len(_PRODUCT_ID.findall(message)) != 1:
            return None, None
        rupees, dot, fraction = command.group(2).replace(",", "").partition(".")
        cents = int(rupees) * 100 + int(fraction.ljust(2, "0") if dot else "0")
        if cents > 100_000_000:
            return None, None
        product = next((row for row in order_service.list_products(owner)
                        if row["id"] == product_id), None)
        if not product or product["price_cents"] == cents:
            return None, None
        return product_id, {
            "product_id": product_id, "expected_price_cents": product["price_cents"],
            "new_price_cents": cents,
        }
    return None, None


def _refund_target(db, owner: dict, owner_id: str, message: str) -> str | None:
    """Resolve a saved order before offering an approval; never execute it."""
    if owner.get("demo") is False:
        # The signed-in owner's UC-4 orders live in SQLite, not db.orders.
        # Refuse ambiguous requests, including two different valid IDs.
        order = _real_order_for_action(owner, message)
        return order["id"] if order else None

    # Keep the separately owned synthetic Mongo orders for the demo account.
    current_orders = db.orders.find(
        {"owner_id": owner_id}, {"_id": 1, "order_number": 1, "demo_order_ref": 1}
    )
    casefolded = message.casefold()
    return next((
        str(order.get("order_number") or order.get("demo_order_ref") or order["_id"])
        for order in current_orders
        if str(order.get("order_number") or order.get("demo_order_ref") or order["_id"]).casefold()
        in casefolded
    ), None)


def _save_interaction(db, *, owner_id: str, conversation_id: str, request: str,
                      response: dict, status: str, graph_run_id: str | None = None) -> None:
    existing = (db.agent_runs.find_one({
        "graph_run_id": graph_run_id, "owner_id": owner_id,
        "conversation_id": conversation_id,
    }) if graph_run_id else None)
    if existing:
        # A prior attempt may have saved the chat but failed before linking an
        # approval or writing the audit event. Repair both on checkpoint replay.
        run_id = str(existing["_id"])
        record_conversation_activity(db, owner_id, conversation_id, request,
                                     at=existing.get("created_at"))
    else:
        run_id = record_run(db, owner_id=owner_id, conversation_id=conversation_id,
                            request=request, response=response, status=status, graph_run_id=graph_run_id)
    if response["approval_request_id"]:
        db.approval_requests.update_one(
            {"_id": ObjectId(response["approval_request_id"]),
             "owner_id": owner_id, "conversation_id": conversation_id},
            {"$set": {"run_id": ObjectId(run_id)}},
        )
    record_uc2_audit(
        db,
        owner_id=owner_id,
        conversation_id=conversation_id,
        run_id=run_id,
        status=status,
        routed_agents=response["routed_agents"],
    )


class OwnerRequestContext(TypedDict):
    """Per-request dependencies stay out of graph state and saved history."""

    db: Any
    owner_id: str


class OwnerRequestState(TypedDict, total=False):
    """State shared by the explicit LangGraph owner-request nodes."""

    message: str
    conversation_id: str | None
    original_message: str
    agent_settings: dict
    session_id: str
    conversation_context: list[dict]
    agent_traces: dict
    agent_clarifications: list[str]
    pending_request: str | None
    full_request: str
    graph_run_id: str
    review_agents: bool
    started: float
    labels: list[str]
    mode: str
    warnings: list[str]
    meaningful: list[str]
    outside: bool
    pending_action: str | None
    action_target: str | None
    action_changes: dict | None
    action_ambiguous: bool
    needs_clarification: bool
    routing_seconds: float
    agent_results: dict[str, str]
    agent_errors: dict[str, str]
    successful_intents: list[str]
    displayed_risk_order_ids: list[str]
    review_decisions: dict[str, str]
    agent_timings: dict[str, float]
    approval_request_id: str | None
    can_queue_approval: bool
    response: dict
    status: str


def _load_context(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    """Authenticate the owner, load a conversation, then start routing timing."""
    message = state.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
        raise ValueError("Owner message must have between 1 and 2000 characters")
    db, owner_id = runtime.context["db"], runtime.context["owner_id"]
    owner = _owner_record(db, owner_id)
    if not owner:
        raise ValueError("Business Owner account is unavailable")
    raw_agent_settings = owner.get("agent_settings") or {}
    agent_settings = {
        code: bool(raw_agent_settings.get(code, False))
        for code in (customer_commerce.CODE, inventory_logistics.CODE)
    }
    if not any(agent_settings.get(code, False) for code in (customer_commerce.CODE, inventory_logistics.CODE)):
        raise ValueError("Enable at least one available agent before sending a request")
    original_message = message.strip()
    session = get_or_create_session(db, owner_id, state.get("conversation_id"))
    full_request = message_with_context(session, original_message)
    recent = list(db.agent_runs.find({'owner_id':owner_id,'conversation_id':session['_id']},
                   {'request':1,'reply':1,'routed_agents':1,'agent_traces':1}).sort('created_at',-1).limit(3))
    recent.reverse()
    conversation_context = [{'request':row.get('request','')[:500],
                             'reply':row.get('reply','')[:1200],
                             'agents':row.get('routed_agents',[]),
                             'catalogue_only':bool(row.get('agent_traces')) and row.get('routed_agents')==['inventory_logistics'] and all(t.get('tools') and all(tool.get('tool')=='query_catalogue' for tool in t['tools']) for t in row.get('agent_traces',{}).values())} for row in recent]
    return {
        "agent_settings": agent_settings, "session_id": session["_id"],
        "pending_request": session.get("pending_request"),
        "conversation_context": conversation_context,
        "original_message": original_message, "full_request": full_request,
        "started": perf_counter(),
    }


def _classify(state: OwnerRequestState) -> dict:
    """Use the configured LLM as an intent classifier, or label a rule demo."""
    full_request = state["full_request"]
    if any(action in {"refund", "ship", "price_change"}
           for action in requested_actions(full_request)):
        # A business command must match the exact saved target and owner
        # approval path. Do not delay validation or send its IDs to an LLM.
        return {
            "labels": detect_intents(full_request), "mode": "rule-based-demo",
            "warnings": ["Business actions use local validation; the LLM was not called."],
        }
    try:
        ai_labels, ai_status = classify_owner_request(full_request)
    except Exception:
        ai_labels, ai_status = None, "failed"
    labels = validated_intents(ai_labels)
    if ai_status in {"groq"} and labels:
        # Successful model decisions must not be broadened by negated keywords.
        mode = ai_status
    else:
        from ...core.config import get_settings
        settings=get_settings()
        if settings.agentic_enabled and settings.llm_provider=='groq' and settings.groq_api_key:
            return {'labels':[], 'mode':'ai-unavailable', 'warnings':['AI routing was unavailable; no keyword or template fallback was used.']}
        labels = detect_intents(full_request)
        mode = "rule-based-demo"
    warning = _llm_warning(ai_status)
    return {"labels": labels, "mode": mode, "warnings": [warning] if warning else []}


def _route(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    """Decide if clarification is needed before any specialist handles data."""
    meaningful = [label for label in state["labels"] if label in _HANDLERS]
    outside = any(label in {"risk", "unsupported"} for label in state["labels"])
    pending_action = sensitive_action(state["full_request"])
    if pending_action == "ship":
        # Shipping is owned by Supply Chain, not the general orders handler.
        meaningful = [label for label in meaningful if label != "orders"]
    multi_action = len(requested_actions(state["full_request"])) > 1
    owner = (_owner_record(runtime.context["db"], runtime.context["owner_id"])
             if pending_action in {"refund", "ship", "price_change"} else None)
    if pending_action in {"refund", "ship", "price_change"} and owner is None:
        raise ValueError("Business Owner account is unavailable")
    target, changes = (_proposed_action(runtime.context["db"], owner,
                                        runtime.context["owner_id"], pending_action, state["full_request"])
                       if pending_action in {"refund", "ship", "price_change"} and not multi_action
                       else (None, None))
    target_found = pending_action not in {"refund", "ship", "price_change"} or target is not None
    needs_clarification = ((not meaningful and (not outside or set(state['labels']) == {'unsupported'}))
                           or multi_action or not target_found)
    if not needs_clarification:
        clear_pending(runtime.context["db"], {"_id": state["session_id"], "owner_id": runtime.context["owner_id"]})
    routing_seconds = perf_counter() - state["started"]
    warnings = list(state["warnings"])
    if routing_seconds > 3.0:
        warnings.append(f"Intent routing took {routing_seconds:.2f}s; target is at most 3s before agent processing.")
    return {
        "meaningful": meaningful, "outside": outside,
        "pending_action": pending_action, "action_target": target,
        "action_changes": changes, "action_ambiguous": multi_action,
        "needs_clarification": needs_clarification,
        "routing_seconds": routing_seconds, "warnings": warnings,
    }


def _route_next(state: OwnerRequestState) -> str:
    if state["needs_clarification"]:
        return "clarify"
    if any(label in {"products", "stock", "shipping"} for label in state["meaningful"]):
        return "inventory_agent"
    if "orders" in state["meaningful"]:
        return "commerce_agent"
    return "approval"


def _clarify(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    if state.get('mode')=='ai-unavailable' or state.get("action_ambiguous") or state["pending_action"] in {"ship", "price_change"} or (
            state["pending_action"] == "refund" and _ORDER_ID.findall(state["full_request"])):
        # A corrected command must not inherit a stale/invalid business target.
        clear_pending(runtime.context["db"], {
            "_id": state["session_id"], "owner_id": runtime.context["owner_id"],
        })
    else:
        save_pending(runtime.context["db"], {
            "_id": state["session_id"], "owner_id": runtime.context["owner_id"],
            "pending_request": state.get("pending_request"),
        }, state["full_request"])
    if state.get('mode')=='ai-unavailable':
        reply = "AI routing is temporarily unavailable. Please retry your question. No template answer was substituted."
    elif state.get("action_ambiguous"):
        reply = "Please send one business action per chat request. Nothing was changed."
    elif state["pending_action"] == "refund":
        reply = "Which eligible saved order ID should I use for the refund approval request? No refund was processed."
    elif state["pending_action"] == "ship":
        reply = "Use: Ship order <saved 16-character order ID>. The order must be confirmed and payment verified where required; no courier was booked."
    elif state["pending_action"] == "price_change":
        reply = "Use: Set price of product <saved product ID> to PKR 1,200.00. The price must be different and at most PKR 1,000,000.00."
    else:
        reply = ("How can I help you with your store? You can ask about products, stock, shipment status, "
                 "or recent orders. For example: Show current stock, Which product is most expensive?, "
                 "or Show recent orders. What would you like to check?")
    return {
        "response": {
            "conversation_id": state["session_id"], "reply": reply,
            "routed_agents": [], "needs_clarification": True,
            "mode": state["mode"], "routing_seconds": state["routing_seconds"],
            "warnings": state["warnings"], "approval_request_id": None,
            "displayed_risk_order_ids": [],
        },
        "status": "clarification_pending",
    }


def _run_domain(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext], code: str) -> dict:
    """Run one registered specialist, retaining per-intent errors for ordered reply."""
    results = dict(state.get("agent_results") or {})
    errors = dict(state.get("agent_errors") or {})
    successful = list(state.get("successful_intents") or [])
    timings = dict(state.get("agent_timings") or {})
    displayed_risk_order_ids: list[str] = []
    started = monotonic()
    catalogue_reasoning = None
    for label in state["meaningful"]:
        agent = _HANDLERS[label]
        if agent.CODE != code:
            continue
        if not state["agent_settings"].get(agent.CODE, False):
            errors[label] = f"{agent.LABEL} (disabled)"
            continue
        try:
            from .owner_agent import answer as reason_over_tools
            reasoning = (catalogue_reasoning if catalogue_reasoning is not None and label in ('products','stock') else
                         reason_over_tools(runtime.context['db'],runtime.context['owner_id'],
                         code,label,state['full_request'],state.get('conversation_context',[]))
                         if not state.get('pending_action') else None)
            if reasoning and reasoning.get('reasoning_provider')=='groq' and reasoning['status']=='completed':
                state['mode']='groq'
            if reasoning and reasoning.get('generative_catalogue'):
                catalogue_reasoning=reasoning
            if reasoning and reasoning['status'] in ('completed','clarification'):
                result = reasoning['reply']
                if reasoning['status']=='clarification':
                    state['agent_clarifications']=list(state.get('agent_clarifications',[]))+[label]
                    save_pending(runtime.context['db'],{'_id':state['session_id'],'owner_id':runtime.context['owner_id']},state['original_message'])
                if label=='orders' and reasoning.get('displayed_risk_order_ids'):
                    result=customer_commerce.OrderAnswer(result,reasoning['displayed_risk_order_ids'])
            elif reasoning and reasoning['status']=='handover':
                result = "I couldn't complete the AI analysis for this question. Please retry; I haven't substituted a catalogue listing."
            else:
                result = agent.handle(runtime.context["db"], runtime.context["owner_id"],
                                      label, state["full_request"])
            if reasoning:
                traces=dict(state.get('agent_traces') or {})
                traces[label]={'status':reasoning['status'],'tools':reasoning.get('trace',[])}
                state['agent_traces']=traces
                if reasoning['status']=='handover':
                    state['warnings']=list(state.get('warnings',[]))+['Specialist AI analysis was unavailable; no template answer was substituted.']
            if isinstance(result, str) and result.strip():
                results[label] = str(result)
                successful.append(label)
                if code == customer_commerce.CODE and label == "orders":
                    # A specialist-produced string carries IDs obtained from
                    # the *same* owner-scoped SQLite query as its rendered
                    # list. Never search the response/LLM/customer text for
                    # identifiers to authorize a contextual order decision.
                    proposed = getattr(result, "displayed_risk_order_ids", ())
                    if (isinstance(proposed, tuple) and len(proposed) <= 5
                            and all(isinstance(value, str)
                                    and re.fullmatch(r"[A-F0-9]{16}", value)
                                    for value in proposed)):
                        displayed_risk_order_ids = list(proposed)
            else:
                # An empty or invalid handler response is a missing result.
                errors[label] = f"{agent.LABEL} (no result)"
        except Exception:
            # Internal database/provider exceptions must not reach the owner.
            errors[label] = f"{agent.LABEL} (failed)"
    timings[code] = round((monotonic() - started) * 1000, 2)
    update = {"mode":state.get("mode","rule-based-demo"),"agent_results": results, "agent_errors": errors,
              "successful_intents": successful, "agent_timings": timings,
              "agent_traces":state.get('agent_traces',{}),"agent_clarifications":state.get('agent_clarifications',[]),"warnings":state.get('warnings',[])}
    if code == customer_commerce.CODE:
        update["displayed_risk_order_ids"] = displayed_risk_order_ids
    return update


def _inventory_agent(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    return _run_domain(state, runtime, inventory_logistics.CODE)


def _inventory_next(state: OwnerRequestState) -> str:
    if state.get("review_agents") and any(
        label in (state.get("agent_results") or {}) for label in ("products", "stock", "shipping")
    ):
        return "review_inventory"
    return "commerce_agent" if "orders" in state["meaningful"] else "approval"


def _after_inventory_review(state: OwnerRequestState) -> str:
    return "commerce_agent" if "orders" in state["meaningful"] else "approval"


def _commerce_agent(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    return _run_domain(state, runtime, customer_commerce.CODE)


def _commerce_next(state: OwnerRequestState) -> str:
    if state.get("review_agents") and "orders" in (state.get("agent_results") or {}):
        return "review_commerce"
    return "approval"


def _review_domain(state: OwnerRequestState, code: str, label: str) -> dict:
    """Pause one specialist's draft and apply only the signed-in owner's decision.

    The node is restarted when the graph resumes, so no database writes occur
    before the interrupt. Each domain gets its own sequential review step.
    """
    labels = [intent for intent in state["meaningful"] if _HANDLERS[intent].CODE == code
              and intent in (state.get("agent_results") or {})]
    if not labels:
        return {}
    draft = "\n\n".join(state["agent_results"][intent] for intent in labels)
    decision = interrupt({
        "agent_code": code, "agent_label": label,
        "draft": draft, "request": state["original_message"],
    })
    if not isinstance(decision, dict) or decision.get("decision") not in {"approve", "edit", "reject"}:
        raise ValueError("A valid Owner review decision is required")
    choice = decision["decision"]
    results = dict(state.get("agent_results") or {})
    errors = dict(state.get("agent_errors") or {})
    reviewed = dict(state.get("review_decisions") or {})
    reviewed[code] = choice
    if choice == "reject":
        for intent in labels:
            results.pop(intent, None)
            errors[intent] = f"{label} (Owner rejected draft)"
    elif choice == "edit":
        edited = decision.get("edited_text")
        if not isinstance(edited, str) or not edited.strip() or len(edited) > 5000:
            raise ValueError("The edited draft must contain between 1 and 5000 characters")
        results[labels[0]] = f"Owner-edited {label} response: {edited.strip()}"
        for intent in labels[1:]:
            results.pop(intent, None)
    return {"agent_results": results, "agent_errors": errors, "review_decisions": reviewed}


def _review_inventory(state: OwnerRequestState) -> dict:
    return _review_domain(state, inventory_logistics.CODE, inventory_logistics.LABEL)


def _review_commerce(state: OwnerRequestState) -> dict:
    return _review_domain(state, customer_commerce.CODE, customer_commerce.LABEL)


def _approval(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    """Queue matched, specialist-reviewed proposal; never execute the write."""
    action = state["pending_action"]
    intent, specialist = {
        "refund": ("orders", customer_commerce),
        "ship": ("shipping", inventory_logistics),
        "price_change": ("products", inventory_logistics),
    }.get(action, (None, None))
    can_queue = bool(intent and intent in state["meaningful"] and state.get("action_target")
                     and state["agent_settings"].get(specialist.CODE, False)
                     and intent in (state.get("agent_results") or {})
                     and (state.get("review_decisions") or {}).get(specialist.CODE) != "reject")
    approval_id = None
    if can_queue:
        approval_id = queue_owner_approval(
            runtime.context["db"], owner_id=runtime.context["owner_id"],
            conversation_id=state["session_id"], action=action,
            message=state["full_request"], target=state["action_target"],
            proposed_changes=state.get("action_changes"),
        )
    return {"can_queue_approval": can_queue, "approval_request_id": approval_id}


def _compose(state: OwnerRequestState) -> dict:
    """Merge specialist facts in intent order, preserving the public API shape."""
    results_by_intent = state.get("agent_results") or {}
    errors = state.get("agent_errors") or {}
    successful = set(state.get("successful_intents") or [])
    results = list(dict.fromkeys(results_by_intent[label] for label in state["meaningful"] if label in results_by_intent))
    unavailable = [errors[label] for label in state["meaningful"] if label in errors]
    routed_agents: list[str] = []
    for label in state["meaningful"]:
        code = _HANDLERS[label].CODE
        if label in successful and code not in routed_agents:
            routed_agents.append(code)
    if "risk" in state["labels"]:
        unavailable.append("Risk and trust features (unavailable)")
    if "unsupported" in state["labels"]:
        unavailable.append("Request outside available agent scope")
    pending_action = state["pending_action"]
    approval_id = state["approval_request_id"]
    reply = build_reply(
        results, unavailable, out_of_scope=state["outside"],
        approval_action=pending_action if state["can_queue_approval"] else None,
        future_approval_action=pending_action if pending_action and not state["can_queue_approval"] else None,
    )
    response = {
        "conversation_id": state["session_id"], "reply": reply,
        "routed_agents": routed_agents, "needs_clarification": bool(state.get('agent_clarifications')),
        "mode": state["mode"], "routing_seconds": state["routing_seconds"],
        "warnings": state["warnings"], "approval_request_id": approval_id,
        "agent_traces":state.get('agent_traces',{}),
        "displayed_risk_order_ids": (
            list(state.get("displayed_risk_order_ids") or [])
            if "orders" in results_by_intent and "orders" in successful
            and (state.get("review_decisions") or {}).get(customer_commerce.CODE)
            not in {"edit", "reject"} else []
        ),
    }
    status = "clarification_pending" if state.get('agent_clarifications') else ("partial" if unavailable else ("pending_approval" if approval_id else "completed"))
    return {"response": response, "status": status}


def _persist(state: OwnerRequestState, runtime: Runtime[OwnerRequestContext]) -> dict:
    _save_interaction(
        runtime.context["db"], owner_id=runtime.context["owner_id"],
        conversation_id=state["session_id"], request=state["original_message"],
        response=state["response"], status=state["status"],
        graph_run_id=state.get("graph_run_id"),
    )
    return {"response": state["response"]}


def build_owner_request_graph(checkpointer=None):
    """Compile owner workflow with per-agent reviews and optional checkpoints."""
    graph = StateGraph(OwnerRequestState, context_schema=OwnerRequestContext)
    graph.add_node("load_context", _load_context)
    graph.add_node("classify", _classify)
    graph.add_node("route", _route)
    graph.add_node("clarify", _clarify)
    graph.add_node("inventory_agent", _inventory_agent)
    graph.add_node("review_inventory", _review_inventory)
    graph.add_node("commerce_agent", _commerce_agent)
    graph.add_node("review_commerce", _review_commerce)
    graph.add_node("approval", _approval)
    graph.add_node("compose", _compose)
    graph.add_node("persist", _persist)
    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "classify")
    graph.add_edge("classify", "route")
    graph.add_conditional_edges("route", _route_next, {
        "clarify": "clarify", "inventory_agent": "inventory_agent",
        "commerce_agent": "commerce_agent", "approval": "approval",
    })
    graph.add_edge("clarify", "persist")
    graph.add_conditional_edges("inventory_agent", _inventory_next, {
        "review_inventory": "review_inventory", "commerce_agent": "commerce_agent", "approval": "approval",
    })
    graph.add_conditional_edges("review_inventory", _after_inventory_review, {
        "commerce_agent": "commerce_agent", "approval": "approval",
    })
    graph.add_conditional_edges("commerce_agent", _commerce_next, {
        "review_commerce": "review_commerce", "approval": "approval",
    })
    graph.add_edge("review_commerce", "approval")
    graph.add_edge("approval", "compose")
    graph.add_edge("compose", "persist")
    graph.add_edge("persist", END)
    return graph.compile(checkpointer=checkpointer)


OWNER_REQUEST_GRAPH = build_owner_request_graph()


def process_owner_request(db, owner_id: str, message: str, conversation_id: str | None = None,
                          *, review_agents: bool = False) -> dict:
    """Run each request on an isolated checkpointed thread and return its reply."""
    from .review_service import run_owner_graph_request

    return run_owner_graph_request(db, owner_id, message, conversation_id, review_agents=review_agents)
