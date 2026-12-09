import { useEffect, useRef, useState } from 'react';
import { eraseCustomerConversation, getConversations, getConversation, getCustomerComplaints, handoverConversation, sendConversationReply } from '../../api/client.js';

const id = () => (globalThis.crypto?.randomUUID?.() || `local-${Date.now()}-${Math.random()}`);
const asTime = (value) => value ? new Date(value).toLocaleString() : '';
const channelLabel = (channel, provider) => channel === 'whatsapp' ? (provider === 'whapi' ? 'WhatsApp · Whapi' : 'WhatsApp') : channel === 'storefront' ? 'Web customer' : 'Local test';
const languageLabel = (language) => ({ en: 'English', ur: 'Urdu', roman_ur: 'Roman Urdu' }[language] || 'English');
const complaintNeedsReview = (complaint) => !['owner_replied', 'resolved', 'closed'].includes(complaint.status);
const attentionReason = (reason) => ({
  meta_rate_limited: 'Meta temporarily limited message sending. Check the delivery status and follow up with the customer.',
  meta_outcome_unknown: 'Meta may already have sent this reply. Check the customer’s phone before sending it again.',
  whapi_rate_limited: 'Whapi temporarily limited message sending. Check the delivery status and follow up with the customer.',
  whapi_outcome_unknown: 'Whapi may already have sent this reply. Check the customer’s phone before sending it again.',
  service_window_closed: 'The WhatsApp customer-service window closed. Wait for a new customer message before replying.',
}[reason] || 'A WhatsApp reply needs owner review. Check its delivery status before replying.');

export default function ConversationsPage({ token }) {
  const [items, setItems] = useState([]);
  const [complaints, setComplaints] = useState([]);
  const [selectedId, setSelectedId] = useState('');
  const [conversation, setConversation] = useState(null);
  const [threadLoading, setThreadLoading] = useState(false);
  const [reply, setReply] = useState('');
  const [copyStatus, setCopyStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const pendingReply = useRef('');
  const selectedIdRef = useRef('');
  const detailVersion = useRef(0);
  const detailLoadingRef = useRef(false);
  const busyRef = useRef(false);

  function focusConversation(nextId) {
    if (nextId === selectedIdRef.current) return;
    selectedIdRef.current = nextId;
    detailVersion.current += 1; // Ignore in-flight detail requests for the previous customer.
    detailLoadingRef.current = !!nextId;
    setSelectedId(nextId);
    setConversation(null);
    setThreadLoading(!!nextId);
    setReply('');
    setCopyStatus('');
    pendingReply.current = '';
  }

  async function loadDetail(nextId, isActive = () => true) {
    const version = ++detailVersion.current;
    try {
      const detail = await getConversation(token, nextId);
      if (isActive() && version === detailVersion.current && selectedIdRef.current === nextId) {
        setConversation(detail.conversation);
        detailLoadingRef.current = false;
        setThreadLoading(false);
      }
    } catch (cause) {
      if (isActive() && version === detailVersion.current && selectedIdRef.current === nextId) {
        setError(cause.message);
        detailLoadingRef.current = false;
        setThreadLoading(false);
      }
    }
  }

  async function refresh(preferredId = '') {
    const result = await getConversations(token);
    const conversations = result.items || [];
    setItems(conversations);
    // Read the current selection after the list request: the owner may have
    // selected another customer while Refresh was in flight.
    const current = selectedIdRef.current;
    const nextId = [preferredId, current].find((candidate) =>
      candidate && conversations.some((item) => item.id === candidate)) || conversations[0]?.id || '';
    focusConversation(nextId);
    if (nextId) await loadDetail(nextId);
  }

  useEffect(() => {
    let active = true;
    selectedIdRef.current = '';
    detailVersion.current += 1;
    setSelectedId('');
    setConversation(null);
    detailLoadingRef.current = false;
    setThreadLoading(false);
    setItems([]);
    getConversations(token).then((result) => {
      if (!active) return;
      setItems(result.items || []);
      const firstId = result.items?.[0]?.id || '';
      if (!firstId) return;
      focusConversation(firstId);
      return loadDetail(firstId, () => active);
    }).catch((cause) => { if (active) setError(cause.message); });
    return () => { active = false; detailVersion.current += 1; };
  }, [token]);

  useEffect(() => {
    let active = true;
    const interval = setInterval(async () => {
      if (busyRef.current) return;
      try {
        const result = await getConversations(token);
        if (!active || busyRef.current) return;
        const conversations = result.items || [];
        setItems(conversations);
        const current = selectedIdRef.current;
        const nextId = current && conversations.some((item) => item.id === current)
          ? current : conversations[0]?.id || '';
        const selectionChanged = nextId !== current;
        focusConversation(nextId);
        // Polling should not supersede an owner-initiated conversation load.
        if (nextId && (selectionChanged || !detailLoadingRef.current)) {
          await loadDetail(nextId, () => active && !busyRef.current);
        }
      } catch {
        // A temporary polling failure must not erase the open conversation.
      }
    }, 5000);
    return () => { active = false; clearInterval(interval); };
  }, [token, selectedId]);

  useEffect(() => {
    let active = true;
    const load = () => getCustomerComplaints(token)
      .then((result) => { if (active) setComplaints(result.items || []); })
      .catch(() => { /* Keep the current inbox usable if event history is unavailable. */ });
    load();
    const interval = setInterval(load, 10000);
    return () => { active = false; clearInterval(interval); };
  }, [token]);

  async function select(nextId) {
    if (busyRef.current || nextId === selectedIdRef.current) return;
    setError('');
    focusConversation(nextId);
    await loadDetail(nextId);
  }

  async function perform(action) {
    if (busyRef.current) return;
    busyRef.current = true;
    detailVersion.current += 1;
    setBusy(true);
    setError('');
    try { await action(); }
    catch (cause) { setError(cause.message); }
    finally { busyRef.current = false; setBusy(false); }
  }

  function changeMode() {
    const target = conversation?.id === selectedIdRef.current ? conversation : null;
    if (!target) return;
    perform(async () => {
      const mode = target.mode === 'human' ? 'bot' : 'human';
      const result = await handoverConversation(token, target.id, mode);
      if (selectedIdRef.current === target.id) setConversation(result.conversation);
      await refresh(target.id);
    });
  }

  async function copyThreadId() {
    const target = conversation?.id === selectedIdRef.current ? conversation : null;
    if (!target || target.channel !== 'whatsapp') return;
    try {
      await navigator.clipboard.writeText(target.id);
      if (selectedIdRef.current === target.id) setCopyStatus('Copied');
    } catch {
      setError('Could not copy the WhatsApp thread ID.');
    }
  }

  function sendReply(event) {
    event.preventDefault();
    const text = reply.trim();
    const target = conversation?.id === selectedIdRef.current ? conversation : null;
    if (!target || target.mode !== 'human' || !text) return;
    if (!pendingReply.current) pendingReply.current = id();
    const externalId = pendingReply.current;
    perform(async () => {
      const result = await sendConversationReply(token, target.id, { text, external_id: externalId });
      pendingReply.current = '';
      setReply('');
      if (selectedIdRef.current === target.id) setConversation(result.conversation);
      await refresh(target.id);
    });
  }

  function eraseCustomer(allRecords = false) {
    allRecords = allRecords === true;
    const target = conversation?.id === selectedIdRef.current ? conversation : null;
    if (!target || busyRef.current) return;
    if (!window.confirm(allRecords ? 'Remove this customer’s local account, sessions, messages and contact details from closed orders? Stock and financial records remain anonymous. Resolve active orders and queued messages first. This cannot remove messages already delivered by external providers.' : 'Permanently erase this customer’s local conversation, profile, messages and complaints? Orders and the account remain. Queued or sending WhatsApp replies must finish first.')) return;
    perform(async () => {
      try {
        await eraseCustomerConversation(token, target.id, false, allRecords ? 'all_local' : 'conversation');
      } catch (cause) {
        if (cause.status !== 409 || !cause.message.toLowerCase().includes('uncertain delivery')) throw cause;
        if (!window.confirm('A WhatsApp reply has an uncertain delivery outcome. The provider may already have delivered it. Erase local data anyway? This cannot unsend the reply.')) return;
        await eraseCustomerConversation(token, target.id, true, allRecords ? 'all_local' : 'conversation');
      }
      if (selectedIdRef.current === target.id) focusConversation('');
      setItems((previous) => previous.filter((item) => item.id !== target.id));
      setComplaints((previous) => previous.filter((item) => item.conversation_id !== target.id));
      await refresh();
    });
  }

  const activeConversation = conversation?.id === selectedId ? conversation : null;
  const canReply = activeConversation?.mode === 'human';
  const pendingWebQueries = items.reduce((total, item) => total + (item.channel === 'storefront'
    ? Number(item.pending_customer_queries || 0) : 0), 0);
  // Put the web reply action next to the selected request. The message list
  // can scroll independently, so a composer below it is easy to miss.
  const replyForm = activeConversation && <form className="feature-form" onSubmit={sendReply}><label htmlFor="inbox-owner-reply">Reply as owner</label><div className="feature-row"><input id="inbox-owner-reply" value={reply} maxLength={2000} onChange={(event) => { setReply(event.target.value); pendingReply.current = ''; }} disabled={busy || !canReply} placeholder={canReply ? 'Write a reply...' : 'Take over before replying'} /><button type="submit" className="button button--primary" disabled={busy || !canReply || !reply.trim()}>{activeConversation.channel === 'whatsapp' ? 'Queue WhatsApp reply' : activeConversation.channel === 'storefront' ? 'Reply to web customer' : 'Save local reply'}</button></div><p>{activeConversation.channel === 'whatsapp' ? `Replies are queued for ${activeConversation.provider === 'whapi' ? 'Whapi' : 'Meta'} within the 24-hour customer service window. Accepted means the provider received the request, not that the customer received it.` : activeConversation.channel === 'storefront' ? 'Your reply is saved to this web conversation. Account customers can read it after signing in; guest visitors can read it while their visitor session remains active. No WhatsApp message is sent.' : 'Local test replies are saved here and are not sent to WhatsApp.'}</p></form>;
  const lastOutboundStatus = activeConversation?.channel === 'whatsapp'
    ? [...(activeConversation.messages || [])].reverse()
      .find((message) => message.role !== 'customer')?.delivery_status
    : null;
  const deliveryAttention = activeConversation?.delivery_attention;

  return <div className="feature-page" aria-label="Customer conversation inbox">
    {error && <div className="feature-error" role="alert">{error}</div>}
    <div className="feature-tools"><p>Web customer requests appear here for your review.{pendingWebQueries > 0 && ` ${pendingWebQueries} web ${pendingWebQueries === 1 ? 'query needs' : 'queries need'} a reply.`} WhatsApp conversations appear when configured.</p><button className="button button--quiet" type="button" disabled={busy} onClick={() => perform(() => refresh())}>Refresh</button></div>
    <div className="inbox-grid">
      <div className="inbox-list" aria-label="Conversations">
        {items.length === 0 && <p className="feature-empty">No customer conversations yet.</p>}
        {items.map((item) => {
          const waiting = Number(item.pending_customer_queries || 0);
          const needsAttention = waiting > 0 || (item.channel !== 'storefront'
            && (item.mode === 'human' || item.delivery_attention || item.llm_attention));
          const status = item.channel === 'storefront'
            ? waiting > 0 ? `${waiting} new ${waiting === 1 ? 'query' : 'queries'} · Reply needed` : item.mode === 'human' ? 'Owner review' : 'Agent answered'
            : item.mode === 'human' ? 'Owner handover' : 'Agent active';
          return <button type="button" key={item.id} onClick={() => select(item.id)}
            className={`inbox-item ${selectedId === item.id ? 'inbox-item--active' : ''} ${needsAttention ? 'inbox-item--handover' : ''}`}>
            <strong>{item.customer_name || 'Customer'} · {item.customer_id}</strong>
            <small>{channelLabel(item.channel, item.provider)} · {status}{item.delivery_attention ? ' · Delivery needs review' : ''}{item.llm_attention ? ' · Customer AI unavailable' : ''}{complaints.some((complaint) => complaint.conversation_id === item.id && complaintNeedsReview(complaint)) ? ' · Complaint flagged' : ''} · {asTime(item.updated_at)}</small>
            <span dir="auto">{item.last_customer_query?.text || item.last_message?.text || ''}</span>
          </button>;
        })}
      </div>
      <div className="inbox-thread">
        {activeConversation ? <>
          <div className="inbox-thread__header"><div><strong>{activeConversation.customer_name || activeConversation.customer_id}</strong><small>{channelLabel(activeConversation.channel, activeConversation.provider)} · {activeConversation.customer_id} · {languageLabel(activeConversation.language)}{activeConversation.ai_mode && <span className="inbox-ai-mode">Assistant mode: {activeConversation.ai_mode === 'agentic' ? 'AI with verified business tools' : activeConversation.ai_mode === 'ollama' ? 'local Ollama classifier' : 'local rules'}</span>}</small>{activeConversation.channel === 'whatsapp' && <small><button className="inbox-copy-id" type="button" onClick={copyThreadId}>Copy thread ID</button>{copyStatus && ` · ${copyStatus}`}</small>}</div><div className="inbox-thread__actions"><button className="button button--secondary" type="button" disabled={busy} onClick={changeMode}>{activeConversation.mode === 'human' ? 'Resume agent' : activeConversation.channel === 'storefront' ? 'Review as owner' : 'Take over'}</button><button className="button button--danger" type="button" disabled={busy} onClick={eraseCustomer}>Erase local customer data</button></div></div>
          {activeConversation.channel === 'storefront' && <div className="feature-note">{activeConversation.mode === 'human' ? 'Owner review is active. Reply to the customer below; resume the agent once the latest question is answered.' : 'ShopSync AI answered this customer. You can read the exact question here, or select Review as owner to take over and reply.'}</div>}
          {activeConversation.handover_reason && activeConversation.mode === 'human' && <div className="feature-note">{activeConversation.handover_reason}</div>}
          {complaints.filter((complaint) => complaint.conversation_id === activeConversation.id).map((complaint) => <div className="feature-note" role="status" key={complaint.id}>{!complaintNeedsReview(complaint) ? 'Owner reply saved for this complaint. Review the conversation below.' : complaint.status === 'routed' ? `Complaint routed to ${complaint.assigned_agent === 'inventory_logistics' ? 'Supply Chain & Operations' : 'Customer & Commerce'}. Owner follow-up is still needed.` : complaint.status === 'pending_dispatch' ? 'Complaint routing pending. Owner follow-up is needed.' : 'Complaint needs owner follow-up.'}</div>)}
          <button type="button" className="button button--danger" disabled={busy} onClick={() => eraseCustomer(true)}>Remove customer account and closed-order contact data</button>
          {activeConversation.llm_attention && <div className="feature-note" role="status">Customer intent model is unavailable for this conversation. Review the latest reply; uncertain questions are routed to the owner.</div>}
          {deliveryAttention && <div className="feature-error" role="status">WhatsApp reply {deliveryAttention.status || 'failed'}: {attentionReason(deliveryAttention.reason)}</div>}
          {!deliveryAttention && lastOutboundStatus === 'uncertain' && <div className="feature-error" role="status">A WhatsApp reply has an uncertain delivery outcome. Check the customer’s phone before sending it again; the provider may already have delivered it.</div>}
          {!deliveryAttention && lastOutboundStatus === 'failed' && <div className="feature-error" role="status">A WhatsApp reply failed. Check your connection and the message status before trying again.</div>}
          {!deliveryAttention && lastOutboundStatus === 'expired' && <div className="feature-note" role="status">A WhatsApp reply expired when the 24-hour customer-service window closed. Wait for a new customer message before replying.</div>}
          {activeConversation.channel === 'storefront' && canReply && replyForm}
          <div className="inbox-messages" aria-live="polite">{(activeConversation.messages || []).map((message) => <div className={`inbox-message inbox-message--${message.role} ${['uncertain', 'failed', 'expired'].includes(message.delivery_status) ? 'inbox-message--problem' : ''}`} key={message.id}><strong>{message.role === 'customer' ? 'Customer' : message.role === 'owner' ? 'Owner' : message.role === 'assistant' ? 'Agent' : 'System'}</strong><span dir="auto">{message.text}</span><small>{asTime(message.created_at)} · {message.delivery_status || 'saved'}{message.role === 'assistant' && ['delivered', 'read'].includes(message.delivery_status) && Number.isFinite(message.delivery_latency_seconds) && ` · delivered in ${message.delivery_latency_seconds.toFixed(1)}s`}</small></div>)}</div>
          {activeConversation.channel !== 'storefront' && replyForm}
        </> : <p className="feature-empty" role={threadLoading ? 'status' : undefined}>{threadLoading ? 'Loading conversation…' : 'Select a conversation to see its messages.'}</p>}
      </div>
    </div>
  </div>;
}
