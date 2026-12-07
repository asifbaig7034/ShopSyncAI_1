# Owner review, graph checkpoints and traces

Owner Chat now sends `review_agents=true` for each request. When a saved stock
or product result is available, the Supply Chain & Operations node pauses for the
signed-in owner to **Approve**, **Edit** or **Reject** its draft. A combined
request then continues to the Customer/Commerce node and pauses again for a
separate decision on the order draft. The reply is combined and saved only
after the last pending review. A request that needs clarification follows the
existing clarification flow. API integrations that omit `review_agents` keep
the previous behavior (`false`).

The graph uses LangGraph `interrupt()` and `Command(resume=...)` for each
working specialist, with a separate checkpoint thread for each owner request.
The signed-in owner can refresh Owner Chat and continue a pending review.
**New chat** leaves earlier owner conversations in the account sidebar; selecting
one reloads its saved messages and any pending review. **Rename** edits only
the chat's sidebar title; messages, owner review and activity order stay intact.
The sidebar only lists conversations belonging to the signed-in owner. Only one run can await review
in a conversation at a time. Editing changes
the **draft reply**, not product or order records. Rejecting the Commerce
draft also stops a refund proposal from being queued. Approving the draft
does **not** approve or execute a shipment, price change, refund or payment.
For a real owner, an exact saved target can produce a separate **business
action** card after the draft review; only the card's own decision endpoint
can perform that action. The demo account cannot execute these actions.

| Owner-only API | Purpose |
| --- | --- |
| `POST /api/owner/chat` | Start a request; `review_agents: true` enables the pauses. |
| `GET /api/owner/chat/conversations?limit=50&offset=0` | List the signed-in owner's saved chats, newest activity first; `has_more` supports loading older chats. |
| `PATCH /api/owner/chat/conversations/{conversation_id}` | Rename only the signed-in owner's chat via `{ "title": "..." }`; this leaves messages and last-activity order untouched. |
| `GET /api/owner/chat/pending?conversation_id=...` | Recover the outstanding agent draft after refresh. |
| `POST /api/owner/chat/resume` | Send `conversation_id`, `agent_code`, and `decision` (`approve`, `edit`, `reject`); edits also require `edited_text`. Returns the next pending draft or final answer. |
| `GET /api/owner/chat/approvals?conversation_id=...` | List this owner's business-action proposals and recorded decisions for one saved chat. |
| `POST /api/owner/chat/approvals/{id}/decision` | Explicitly approve or reject a typed action. Approving a refund also requires a nonempty owner reason; rejected or completed actions cannot run again. |
| `GET /api/owner/chat/traces?conversation_id=...` | Inspect owner-scoped graph node names, agent timing and review decisions without revealing checkpoint contents. Owner Chat's **Agent trace** panel uses this endpoint. |
| `GET /api/owner/chat/checkpoints?conversation_id=...` | Inspect checkpoint IDs and steps for debugging. This endpoint does **not** replay an earlier state, which could repeat business side effects. |
| `GET /api/owner/chat/checkpoint?conversation_id=...&run_id=...&checkpoint_id=...` | Inspect the selected historical snapshot's agent drafts and review decisions as the signed-in owner; no actions are re-executed. |

With `MONGODB_URI` set to a reachable real MongoDB, `MongoDBSaver` keeps graph
checkpoints across FastAPI restarts. In the disposable Mongo-compatible demo,
checkpoints are held only in the backend process and a restart loses them.
Checkpoints may include the raw owner request, agent drafts and decisions;
protect the MongoDB instance and limit access to the owner API. The owner chat
history is a separate MongoDB record, not a replacement for checkpoints.

Try `Ship order ORDER_ID`, `Set price of product PRODUCT_ID to PKR 1,200.00`
or `Refund order ORDER_ID` with IDs from the real owner Orders page. The graph
shows each specialist's answer for review first. A second card identifies the
exact saved order or product, its current state, and the proposed action.
Approving shipment marks an already confirmed and paid (when payment is
required) order shipped in the local ledger; it does not create a courier
shipment. Price changes verify the previously displayed price at approval,
leave existing order prices unchanged, and use a durable action key against
duplicate retries. Refund approval requires a reason and checks the current
order and payment status before writing the local reversal. Safepay funds
remain at the provider until the owner completes a manual refund there;
the local status explicitly records that requirement. Refreshing the chat
recovers pending action cards separately from pending answer drafts.

LangSmith is **optional**. Only when the demo owner uses a fictional prompt
and the operator explicitly configures a private LangSmith account/key are
node-level external traces enabled. Inputs, outputs and metadata are hidden;
real owner requests never activate external tracing. Local owner-scoped trace
and checkpoint inspection still work without a LangSmith account. See
[observability setup](uc2-langgraph-observability.md).

From the existing Windows project root, with `.venv` active, install/upgrade
the new packages and run focused tests:

```powershell
Set-Location 'D:\local disk E\ShopSyncAI_UC2_Working_Upgrade\shopsync-ai'
python -m pip install --upgrade -r backend/requirements.txt
python -c "import importlib.metadata as m; print('LangGraph', m.version('langgraph'))"
python -m pytest -q backend/tests/test_uc02_langgraph_hitl.py backend/tests/test_uc02_langgraph.py backend/tests/test_uc02_observability.py backend/tests/test_uc02_orchestrator.py backend/tests/test_uc02_real_order_approval.py
python -m pytest -q backend/tests/test_uc02_agent_action_proposals.py backend/tests/test_uc02_agent_action_decisions.py backend/tests/test_uc04_agent_price.py backend/tests/test_uc04_agent_refund.py
```

`LangGraph` should be at least 1.2 for the synchronous checkpoint durability
used here. Restart FastAPI after upgrading the packages, reload Owner Chat,
and ask `Show stock and recent orders`. Review the Supply Chain & Operations draft,
then the Customer/Commerce draft, and open **Agent trace** to inspect both.
Refresh before reviewing one draft to verify the pending review returns; for
restart persistence, use a real configured MongoDB instead of the disposable
demo database.
