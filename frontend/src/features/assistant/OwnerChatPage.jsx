import Brand from '../../components/Brand.jsx';
import UiIcon from '../../components/UiIcon.jsx';
import OwnerOverview from '../../components/OwnerOverview.jsx';
import { useEffect, useRef, useState } from 'react';
import { decideOwnerActionApproval, getOwnerActionApprovals, getOwnerHistory, getOwnerPendingReview, getOwnerChatTraces, getOwnerChatCheckpoints, getOwnerChatConversations, renameOwnerChat, resumeOwnerReview, sendOwnerRequest, createOwnerChatProduct, productMediaUrl, getConversations, getOrders } from '../../api/client.js';
import AgentTracePanel from './AgentTracePanel.jsx';
import { agentDisplayName } from './agentDisplayName.js';
import OwnerChatList from './OwnerChatList.jsx';
import OwnerReviewCard from './OwnerReviewCard.jsx';
import OwnerActionApprovalCard from './OwnerActionApprovalCard.jsx';
import SettingsPanel from '../setup/SettingsPanel.jsx';
import ConversationsPage from '../inbox/ConversationsPage.jsx';
import '../inbox/owner-attention.css';
import OrdersPage from '../orders/OrdersPage.jsx';
import AgentActivityPage from './AgentActivityPage.jsx';
import './owner-chat-operations.css';
import './owner-chat-product.css';

const conversationKey = (ownerId) => `shopsync-uc2-conversation-id:${ownerId}`;
const attemptKey = (ownerId) => `shopsync-owner-chat-pending-attempt:${ownerId}`;
const productAttemptKey = (ownerId) => `shopsync-owner-chat-product-attempt:${ownerId}`;
const IMAGE_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp']);
const IMAGE_MAX_BYTES = 5 * 1024 * 1024;
const makeId = () => globalThis.crypto?.randomUUID?.()
  || `request-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const directCommand = (value) => /^(?:approve|reject)\s+order\s+[a-f0-9]{16}\s*$/i.test(value)
  || /^order\s+[a-f0-9]{16}\s+ko\s+(?:approve|reject)\s+karo\s*$/i.test(value)
  || /^isko\s+(?:approve|reject)\s+karo\s*$/i.test(value)
  || /^reply\s+to\s+customer(?:\s+[a-f0-9]{32})?\s*:\s*\S[\s\S]*$/i.test(value)
  || /^add\s+(?:[1-9]\d{0,2}|1000)\s+units?\s+to\s+product\s+(?:[a-f0-9]{16}|[a-f0-9]{32})\s*$/i.test(value)
  || /^product\s+(?:[a-f0-9]{16}|[a-f0-9]{32})\s+mein\s+(?:[1-9]\d{0,2}|1000)\s+stock\s+add\s+karo\s*$/i.test(value)
  || /^restock\s+product\s+(?:[a-f0-9]{16}|[a-f0-9]{32})\s+by\s+(?:[1-9]\d{0,2}|1000)\s*$/i.test(value)
  || /^show\s+agent\s+status\s*$/i.test(value)
  || /^(?:enable|disable)\s+(?:customer\s*(?:&|and)?\s*commerce|supply\s*chain\s*(?:&|and)\s*operations|supply\s*chain|inventory\s*(?:&|and)?\s*logistics)\s+agent\s*$/i.test(value)
  || /^(?:customer\s*(?:&|and)?\s*commerce|supply\s*chain\s*(?:&|and)\s*operations|supply\s*chain|inventory\s*(?:&|and)?\s*logistics)\s+agent\s+(?:enable|disable)\s+karo\s*$/i.test(value);
const EXAMPLES = [
  'How many orders have arrived?',
  'Show orders waiting for my approval',
  'Show customer complaints',
  'Show agent status',
];

function savedAttempt(ownerId) {
  try {
    const attempt = JSON.parse(sessionStorage.getItem(attemptKey(ownerId)) || 'null');
    if (attempt && typeof attempt.id === 'string' && /^[A-Za-z0-9_-]{8,100}$/.test(attempt.id)
        && typeof attempt.conversationId === 'string' && attempt.conversationId.length <= 100) {
      // Keep only the idempotency reference across reloads; customer replies
      // and owner chat text must never remain in tab storage after sign-out.
      sessionStorage.setItem(attemptKey(ownerId), JSON.stringify({ id: attempt.id,
        conversationId: attempt.conversationId, reviewAgents: attempt.reviewAgents === true }));
      return { id: attempt.id, conversationId: attempt.conversationId,
        reviewAgents: attempt.reviewAgents === true };
    }
  } catch { /* Optional tab storage must not block owner chat. */ }
  return null;
}

function savedProductAttempt(ownerId) {
  try {
    const attempt = JSON.parse(sessionStorage.getItem(productAttemptKey(ownerId)) || 'null');
    if (attempt && typeof attempt.id === 'string' && /^[A-Za-z0-9_-]{8,100}$/.test(attempt.id)
        && typeof attempt.conversationId === 'string' && attempt.conversationId.length <= 100) {
      return { id: attempt.id, conversationId: attempt.conversationId };
    }
  } catch { /* Do not store photo contents or prevent the owner from opening chat. */ }
  return null;
}

function readPhoto(file) {
  return new Promise((resolve, reject) => {
    if (!(file instanceof File) || !IMAGE_TYPES.has(file.type) || file.size < 1 || file.size > IMAGE_MAX_BYTES) {
      reject(new Error('Choose a JPEG, PNG or WebP photo up to 5 MB.'));
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Could not read the photo. Choose it again.'));
    reader.onload = () => {
      const encoded = typeof reader.result === 'string' ? reader.result.split(',', 2)[1] : null;
      if (!encoded) reject(new Error('Could not read the photo. Choose it again.'));
      else resolve(encoded);
    };
    reader.readAsDataURL(file);
  });
}

function savedConversationId(ownerId) {
  try { return sessionStorage.getItem(conversationKey(ownerId)) || ''; }
  catch { return ''; }
}

function shortTime(date) {
  if (!date) return '';
  const value = new Date(date);
  return Number.isNaN(value.getTime()) ? '' : value.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function historyToMessages(history) {
  return (history || []).flatMap((entry, index) => [
    { id: `old-owner-${index}`, who: 'owner', text: String(entry.request || ''), at: entry.created_at },
    { id: `old-system-${index}`, who: 'system', text: typeof entry.result === 'string' ? entry.result : String(entry.result?.reply || ''), at: entry.created_at, mode: entry.mode, agents: entry.routed_agents || [], warnings: entry.warnings || [], approvalId: entry.approval_request_id, needsClarification: Boolean(entry.needs_clarification), customerCases: entry.customer_cases || [], customerReplyStatus: entry.customer_reply_status },
  ]);
}

function modeLabel(mode) {
  if (mode === 'groq') return 'Groq AI';
  if (mode === 'gemini') return 'Gemini AI';
  if (mode === 'hybrid-ai') return 'Gemini AI · local routing';
  if (mode === 'ai-unavailable') return 'AI temporarily unavailable';
  if (mode === 'ollama') return 'Local Ollama AI';
  if (mode === 'owner-command') return 'Owner action';
  if (mode === 'owner-chat-customer') return 'Customer & Commerce';
  return 'Local rules demo';
}

function ChatMessage({ item, onReplyToCustomer }) {
  return (
    <article className={`message message--${item.who}`}>
      <div className="message__meta">
        <span>{item.who === 'owner' ? 'You' : 'ShopSync AI'}</span>
        {item.at && <time dateTime={item.at}>{shortTime(item.at)}</time>}
      </div>
      <div className="message__body" dir="auto">{item.text}</div>
      {item.who === 'system' && !item.error && (
        <div className="message__details">
          <span className={`badge ${['gemini', 'ollama'].includes(item.mode) ? 'badge--ai' : 'badge--demo'}`}>{modeLabel(item.mode)}</span>
          {item.agents?.length > 0 && <span className="message__agents">Routed: {item.agents.map(agentDisplayName).join(', ')}</span>}
        </div>
      )}
      {item.needsClarification && <div className="message__warning" role="note">Clarification needed. Respond to the guidance above before the request can be routed.</div>}
      {item.warnings?.length > 0 && <div className="message__warning" role="note">{item.warnings.join(' · ')}</div>}
      {item.approvalId && <div className="message__approval" role="note">Business action proposed · <a href={`#owner-action-${item.approvalId}`}>review the separate owner decision</a></div>}
      {item.customerReplyStatus && <div className="message__approval" role="status">{item.customerReplyStatus === 'queued' ? 'Reply queued for WhatsApp. Delivery is not confirmed yet.' : item.customerReplyStatus === 'needs_follow_up' ? 'WhatsApp reply needs owner follow-up. No delivery is claimed.' : item.customerReplyStatus === 'delivered' ? 'WhatsApp delivery recorded.' : 'Reply saved to the customer’s private web conversation.'}</div>}
      {item.product?.image_url && productMediaUrl(item.product.image_url) && (
        <figure className="owner-product-preview">
          <img src={productMediaUrl(item.product.image_url)} alt={item.product.name || 'New product'} />
          <figcaption>New product · ID {item.product.id} · <a href="/" target="_blank" rel="noopener noreferrer">View customer shop ↗</a></figcaption>
        </figure>
      )}
      {item.customerCases?.length > 0 && <div className="owner-chat-cases" aria-label="Customer messages requiring attention">
        {item.customerCases.map((caseItem) => <section className="owner-chat-case" key={`${caseItem.conversation_id}-${caseItem.customer_message_id || caseItem.created_at}`}>
          <strong>{caseItem.category === 'complaint' ? 'Complaint' : 'Customer question'} · {caseItem.channel === 'whatsapp' ? 'WhatsApp' : 'Web shop'}</strong>
          <p dir="auto">{caseItem.text}</p>
          <small>Conversation {caseItem.conversation_id} · {caseItem.status}</small>
          <button className="button button--secondary" type="button" onClick={() => onReplyToCustomer?.(caseItem.conversation_id)}>Reply in this chat</button>
        </section>)}
      </div>}
    </article>
  );
}

export default function OwnerChatPage({ session, onLogout, onProfileSaved }) {
  const token = session.access_token;
  const [conversationId, setConversationId] = useState(() => savedConversationId(session.owner.id));
  const [message, setMessage] = useState('');
  const [reviewAgentDrafts, setReviewAgentDrafts] = useState(false);
  const [messages, setMessages] = useState([]);
  const [pendingReview, setPendingReview] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const [approvalsLoading, setApprovalsLoading] = useState(Boolean(savedConversationId(session.owner.id)));
  const [approvalsError, setApprovalsError] = useState('');
  const [approvalsRevision, setApprovalsRevision] = useState(0);
  const [decidingApprovalId, setDecidingApprovalId] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [loadingPending, setLoadingPending] = useState(Boolean(savedConversationId(session.owner.id)));
  const [traceOpen, setTraceOpen] = useState(false);
  const [traceEvents, setTraceEvents] = useState([]);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState('');
  const [checkpointRuns, setCheckpointRuns] = useState([]);
  const [checkpointLoading, setCheckpointLoading] = useState(false);
  const [checkpointError, setCheckpointError] = useState('');
  const [traceRevision, setTraceRevision] = useState(0);
  const [savedChats, setSavedChats] = useState([]);
  const [savedChatsLoading, setSavedChatsLoading] = useState(false);
  const [savedChatsError, setSavedChatsError] = useState('');
  const [savedChatsHasMore, setSavedChatsHasMore] = useState(false);
  const [savedChatsOffset, setSavedChatsOffset] = useState(0);
  const [savedChatsNextOffset, setSavedChatsNextOffset] = useState(0);
  const [savedChatsRevision, setSavedChatsRevision] = useState(0);
  const [renamingChat, setRenamingChat] = useState(false);
  const [notice, setNotice] = useState('');
  const [pendingAttempt, setPendingAttempt] = useState(() => savedAttempt(session.owner.id));
  const [productOpen, setProductOpen] = useState(() => Boolean(savedProductAttempt(session.owner.id)));
  const [productAttempt, setProductAttempt] = useState(() => savedProductAttempt(session.owner.id));
  const [productName, setProductName] = useState('');
  const [productPrice, setProductPrice] = useState('');
  const [productStock, setProductStock] = useState('');
  const [productImage, setProductImage] = useState(null);
  const [productNotice, setProductNotice] = useState('');
  const [orderCount, setOrderCount] = useState(null);
  const [riskOrders, setRiskOrders] = useState([]);
  const [orderQueueOpen, setOrderQueueOpen] = useState(false);
  const [orderQueueRevision, setOrderQueueRevision] = useState(0);
  const [savingSettings, setSavingSettings] = useState(false);
  const ownerViews = ['overview', 'assistant', 'products', 'inbox', 'orders', 'activity', 'settings'];
  const initialView = ownerViews.includes(window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'overview';
  const [settingsOpen, setSettingsOpen] = useState(initialView === 'settings');
  const [page, setPage] = useState(initialView === 'settings' ? 'overview' : initialView);
  useEffect(() => {
    const syncView = () => {
      if (busy || savingSettings) return;
      const view = window.location.hash.slice(1);
      if (!ownerViews.includes(view)) return;
      setSettingsOpen(view === 'settings');
      if (view !== 'settings') setPage(view);
    };
    window.addEventListener('hashchange', syncView);
    return () => window.removeEventListener('hashchange', syncView);
  }, [busy, savingSettings]);
  const [ownerHandoverCount, setOwnerHandoverCount] = useState(0);
  const bottomRef = useRef(null);
  const justCreatedConversation = useRef('');
  const historyRevision = useRef(0);
  const selectedConversationRevision = useRef(0);
  const chatTitleRevision = useRef(0);
  const composerRef = useRef(null);
  const productImageInputRef = useRef(null);

  useEffect(() => {
    if (!token) return undefined;
    let active = true;
    const check = () => getConversations(token)
      .then(({ items }) => {
        if (active) setOwnerHandoverCount((items || []).filter((item) =>
          item.channel !== 'storefront' && (item.mode === 'human' || item.delivery_attention || item.llm_attention)).length);
      })
      .catch(() => { /* Keep the last count during a temporary inbox failure. */ });
    check();
    const timer = window.setInterval(check, 10000);
    return () => { active = false; window.clearInterval(timer); };
  }, [token]);

  useEffect(() => {
    if (!token || !['assistant', 'overview'].includes(page) || settingsOpen) return undefined;
    let active = true;
    const refresh = () => getOrders(token).then((result) => {
      if (!active) return;
      const orders = Array.isArray(result) ? result : result.items || [];
      setOrderCount(orders.length);
      setRiskOrders(orders.filter((order) => order.status === 'RISK_HOLD' && order.approval?.status === 'PENDING'));
    }).catch(() => { if (active) setOrderCount(null); });
    refresh();
    const timer = window.setInterval(refresh, 30000);
    return () => { active = false; window.clearInterval(timer); };
  }, [token, page, settingsOpen, orderQueueRevision]);

  useEffect(() => {
    if (!token) return undefined;
    let active = true;
    const titleRevision = chatTitleRevision.current;
    setSavedChatsLoading(true);
    setSavedChatsError('');
    getOwnerChatConversations({ token, offset: savedChatsOffset })
      .then((data) => {
        if (!active || titleRevision !== chatTitleRevision.current) return;
        const rows = Array.isArray(data.conversations) ? data.conversations : [];
        setSavedChats((previous) => {
          if (savedChatsOffset === 0) return rows;
          const seen = new Set(previous.map((chat) => chat.conversation_id));
          return [...previous, ...rows.filter((chat) => !seen.has(chat.conversation_id))];
        });
        setSavedChatsNextOffset(savedChatsOffset + rows.length);
        setSavedChatsHasMore(Boolean(data.has_more) && rows.length > 0);
      })
      .catch(() => { if (active && titleRevision === chatTitleRevision.current) setSavedChatsError('Could not load saved chats.'); })
      .finally(() => { if (active) setSavedChatsLoading(false); });
    return () => { active = false; };
  }, [token, savedChatsOffset, savedChatsRevision]);

  useEffect(() => {
    if (!token || !conversationId) return undefined;
    // The first reply is already shown. Reloading on its newly assigned ID
    // can overwrite the reply with an older, in-flight history response.
    if (conversationId === justCreatedConversation.current) {
      justCreatedConversation.current = '';
      return undefined;
    }
    let active = true;
    const revision = historyRevision.current;
    setLoadingHistory(true);
    getOwnerHistory({ token, conversationId })
      .then((data) => {
        if (active && revision === historyRevision.current) {
          setMessages(historyToMessages(data.messages));
          setNotice('');
        }
      })
      .catch((error) => { if (active && revision === historyRevision.current) setNotice(error.message); })
      .finally(() => { if (active && revision === historyRevision.current) setLoadingHistory(false); });
    return () => { active = false; };
  }, [token, conversationId]);

  useEffect(() => {
    if (!token || !conversationId) {
      setLoadingPending(false);
      setPendingReview(null);
      return undefined;
    }
    let active = true;
    const revision = historyRevision.current;
    setLoadingPending(true);
    getOwnerPendingReview({ token, conversationId })
      .then((data) => {
        if (active && revision === historyRevision.current) setPendingReview(data.pending_review || null);
      })
      .catch((error) => {
        if (!active || revision !== historyRevision.current) return;
        if (error.status === 400) {
          changeConversation('');
          setNotice('That saved chat is no longer available. Start a new chat.');
          refreshSavedChats();
        } else setNotice(error.message);
      })
      .finally(() => { if (active && revision === historyRevision.current) setLoadingPending(false); });
    return () => { active = false; };
  }, [token, conversationId]);

  useEffect(() => {
    if (!token || !conversationId) {
      setApprovals([]);
      setApprovalsError('');
      setApprovalsLoading(false);
      return undefined;
    }
    let active = true;
    const revision = selectedConversationRevision.current;
    setApprovalsLoading(true);
    setApprovalsError('');
    getOwnerActionApprovals({ token, conversationId })
      .then((data) => {
        if (active && revision === selectedConversationRevision.current) {
          setApprovals(Array.isArray(data.approvals) ? data.approvals : []);
        }
      })
      .catch((error) => {
        if (active && revision === selectedConversationRevision.current) setApprovalsError(error.message);
      })
      .finally(() => {
        if (active && revision === selectedConversationRevision.current) setApprovalsLoading(false);
      });
    return () => { active = false; };
  }, [token, conversationId, approvalsRevision]);

  useEffect(() => {
    if (!token || !conversationId || !traceOpen) return undefined;
    let active = true;
    const revision = selectedConversationRevision.current;
    setTraceLoading(true);
    setTraceError('');
    getOwnerChatTraces({ token, conversationId })
      .then((data) => { if (active && revision === selectedConversationRevision.current) setTraceEvents(Array.isArray(data.events) ? data.events : []); })
      .catch((error) => { if (active && revision === selectedConversationRevision.current) setTraceError(error.message); })
      .finally(() => { if (active && revision === selectedConversationRevision.current) setTraceLoading(false); });
    return () => { active = false; };
  }, [token, conversationId, traceOpen, traceRevision]);

  useEffect(() => {
    if (!token || !conversationId || !traceOpen) return undefined;
    let active = true;
    const revision = selectedConversationRevision.current;
    setCheckpointLoading(true);
    setCheckpointError('');
    getOwnerChatCheckpoints({ token, conversationId })
      .then((data) => { if (active && revision === selectedConversationRevision.current) setCheckpointRuns(Array.isArray(data.runs) ? data.runs : []); })
      .catch((error) => { if (active && revision === selectedConversationRevision.current) setCheckpointError(error.message); })
      .finally(() => { if (active && revision === selectedConversationRevision.current) setCheckpointLoading(false); });
    return () => { active = false; };
  }, [token, conversationId, traceOpen, traceRevision]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, [messages, pendingReview, approvals, busy, productOpen]);

  function refreshSavedChats() {
    setSavedChatsOffset(0);
    setSavedChatsRevision((revision) => revision + 1);
  }

  function changeConversation(nextId) {
    historyRevision.current += 1;
    selectedConversationRevision.current += 1;
    justCreatedConversation.current = '';
    try {
      if (nextId) sessionStorage.setItem(conversationKey(session.owner.id), nextId);
      else sessionStorage.removeItem(conversationKey(session.owner.id));
    } catch { /* Storage is optional. */ }
    setConversationId(nextId);
    setMessages([]);
    setPendingReview(null);
    setApprovals([]);
    setApprovalsError('');
    setApprovalsLoading(Boolean(nextId));
    setLoadingHistory(Boolean(nextId));
    setLoadingPending(Boolean(nextId));
    setTraceOpen(false);
    setTraceEvents([]);
    setTraceLoading(false);
    setTraceError('');
    setCheckpointRuns([]);
    setCheckpointLoading(false);
    setCheckpointError('');
    setMessage('');
    setNotice('');
    setProductOpen(false);
    setProductName('');
    setProductPrice('');
    setProductStock('');
    setProductImage(null);
    setProductNotice('');
    setPage('assistant');
    setSettingsOpen(false);
  }

  function resetConversation() {
    if (productAttempt) {
      setNotice('A product publish may already have succeeded. Retry the same product and photo before starting another chat.');
      setProductOpen(true);
      return;
    }
    if (pendingAttempt) {
      setNotice('This request may already have reached the server. Retry the exact saved request before starting a new chat, or explicitly discard the retry copy below.');
      return;
    }
    if (!busy && !renamingChat) changeConversation('');
  }

  async function renameConversation(id, title) {
    if (busy || renamingChat) throw new Error('Please wait before renaming this chat.');
    setRenamingChat(true);
    try {
      const result = await renameOwnerChat({ token, conversationId: id, title });
      chatTitleRevision.current += 1;
      setSavedChats((items) => items.map((chat) =>
        chat.conversation_id === id ? { ...chat, title: result.title } : chat
      ));
      return result;
    } finally {
      setRenamingChat(false);
    }
  }

  useEffect(() => { document.title = `ShopSync AI · ${settingsOpen ? 'Settings' : page.charAt(0).toUpperCase() + page.slice(1)}`; }, [page, settingsOpen]);

  function navigate(next) {
    if (busy || savingSettings) return;
    setSettingsOpen(next === 'settings');
    if (next !== 'settings') setPage(next);
    window.location.hash = next;
  }

  function replyMessage(data) {
    return {
      id: `reply-${Date.now()}`, who: 'system', text: data.reply || 'No answer was returned.',
      at: new Date().toISOString(), mode: data.mode, agents: data.routed_agents || [],
      warnings: data.warnings || [], approvalId: data.approval_request_id,
      needsClarification: Boolean(data.needs_clarification),
      customerCases: data.customer_cases || [], customerReplyStatus: data.customer_reply_status,
      product: data.product || null,
    };
  }

  async function decideReview(decision, editedText) {
    if (!token || !conversationId || !pendingReview || busy || loadingPending || loadingHistory) return;
    const review = pendingReview;
    historyRevision.current += 1;
    setNotice('');
    setBusy(true);
    try {
      const data = await resumeOwnerReview({
        token, conversationId, decision, agentCode: review.agent_code, editedText,
      });
      setPendingReview(data.pending_review || null);
      setTraceRevision((revision) => revision + 1);
      if (!data.pending_review) {
        setApprovalsRevision((revision) => revision + 1);
        setMessages((items) => {
          const last = items[items.length - 1];
          const requestMissing = review.request && !(last?.who === 'owner' && last.text === review.request);
          return [...items,
            ...(requestMissing ? [{ id: `owner-resumed-${Date.now()}`, who: 'owner', text: review.request, at: new Date().toISOString() }] : []),
            replyMessage(data),
          ];
        });
      }
    } catch (error) {
      setNotice(`Review was not confirmed: ${error.message}. Refresh the page to check its current state before retrying.`);
    } finally {
      setBusy(false);
      setOrderQueueRevision((revision) => revision + 1);
      refreshSavedChats();
    }
  }

  async function decideApproval(approvalId, decision, reason) {
    if (!token || !conversationId || busy || pendingReview || approvalsLoading || loadingHistory || loadingPending) return;
    const proposal = approvals.find((item) => item.id === approvalId);
    if (!proposal || !(decision === 'reject'
      ? proposal.status === 'pending' && proposal.rejectable
      : (proposal.status === 'pending' && proposal.executable)
        || (proposal.status === 'processing' && proposal.retryable))) return;
    if (decision === 'approve' && proposal.action_type === 'refund' && !reason?.trim()) return;
    setNotice('');
    setDecidingApprovalId(approvalId);
    setBusy(true);
    try {
      const response = await decideOwnerActionApproval({ token, approvalId, decision, reason: reason?.trim() });
      const resolved = response.approval || response;
      if (resolved.id === approvalId) {
        setApprovals((items) => items.map((item) => item.id === approvalId ? resolved : item));
      }
    } catch (error) {
      setNotice(`Business action was not confirmed: ${error.message}. Refresh the proposal status before trying again.`);
    } finally {
      setBusy(false);
      setDecidingApprovalId('');
      setApprovalsRevision((revision) => revision + 1);
      setOrderQueueRevision((revision) => revision + 1);
    }
  }

  function rememberAttempt(attempt) {
    setPendingAttempt(attempt);
    try { sessionStorage.setItem(attemptKey(session.owner.id), JSON.stringify({
      id: attempt.id, conversationId: attempt.conversationId,
      reviewAgents: attempt.reviewAgents === true,
    })); }
    catch { /* Retries remain safe while this tab is open. */ }
  }

  function forgetAttempt() {
    setPendingAttempt(null);
    try { sessionStorage.removeItem(attemptKey(session.owner.id)); }
    catch { /* Optional storage. */ }
  }

  function rememberProductAttempt(attempt) {
    setProductAttempt(attempt);
    try { sessionStorage.setItem(productAttemptKey(session.owner.id), JSON.stringify({
      id: attempt.id, conversationId: attempt.conversationId,
    })); }
    catch { /* Same-page retry remains available with the original file. */ }
  }

  function forgetProductAttempt() {
    setProductAttempt(null);
    try { sessionStorage.removeItem(productAttemptKey(session.owner.id)); }
    catch { /* Optional tab storage. */ }
  }

  async function publishProduct(event) {
    event.preventDefault();
    if (!token || busy || pendingAttempt || loadingHistory || loadingPending) return;
    const name = productName.trim();
    const price = productPrice.trim();
    const stock = productStock.trim();
    if (!name || name.length > 100 || !/^(?:\d+)(?:\.\d{1,2})?$/.test(price)
        || !/^\d+$/.test(stock)) {
      setProductNotice('Enter the product name, PKR price and starting stock before publishing.');
      return;
    }
    const priceCents = Math.round(Number(price) * 100);
    const stockQty = Number(stock);
    if (!Number.isSafeInteger(priceCents) || priceCents < 0 || priceCents > 100_000_000
        || !Number.isSafeInteger(stockQty) || stockQty < 0 || stockQty > 1_000_000) {
      setProductNotice('Price must be PKR 0 to 1,000,000 and starting stock 0 to 1,000,000.');
      return;
    }
    if (!(productImage instanceof File) || !IMAGE_TYPES.has(productImage.type)
        || productImage.size < 1 || productImage.size > IMAGE_MAX_BYTES) {
      setProductNotice('Choose a JPEG, PNG or WebP photo up to 5 MB.');
      return;
    }
    const attempt = productAttempt || { id: makeId(), conversationId, original: { name, priceCents, stockQty, file: productImage } };
    if (productAttempt?.original && (productAttempt.original.name !== name
        || productAttempt.original.priceCents !== priceCents
        || productAttempt.original.stockQty !== stockQty
        || productAttempt.original.file !== productImage)) {
      setProductNotice('Retry the original form and selected photo, or discard the reference after checking the customer shop.');
      return;
    }
    if (productAttempt && productAttempt.conversationId !== conversationId) {
      setProductNotice('Reopen the original owner chat before retrying this product.');
      return;
    }
    setProductNotice('');
    setBusy(true);
    let sentToBackend = false;
    try {
      const encoded = await readPhoto(productImage);
      if (!productAttempt) rememberProductAttempt(attempt);
      sentToBackend = true;
      const data = await createOwnerChatProduct({ token, name, priceCents, stockQty,
        imageMime: productImage.type, imageBase64: encoded,
        clientRequestId: attempt.id, conversationId: attempt.conversationId });
      forgetProductAttempt();
      if (data.conversation_id && data.conversation_id !== conversationId) {
        justCreatedConversation.current = data.conversation_id;
        try { sessionStorage.setItem(conversationKey(session.owner.id), data.conversation_id); } catch { /* Optional tab storage. */ }
        setConversationId(data.conversation_id);
      }
      const sentAt = new Date().toISOString();
      setMessages((items) => [...items,
        { id: `owner-product-${attempt.id}`, who: 'owner',
          text: `Publish ${name} · PKR ${price} · starting stock ${stockQty} · product photo`, at: sentAt },
        { ...replyMessage(data), id: `reply-product-${attempt.id}`, product: data.product || null },
      ]);
      setProductOpen(false);
      setProductName('');
      setProductPrice('');
      setProductStock('');
      setProductImage(null);
      if (productImageInputRef.current) productImageInputRef.current.value = '';
      setProductNotice('');
      setNotice('Product published. Refresh the customer shop to view it.');
    } catch (error) {
      setProductNotice(sentToBackend
        ? `Publish result is uncertain: ${error.message}. Check the shop; if needed, retry the exact same form and photo with the saved reference.`
        : error.message);
    } finally {
      setBusy(false);
      refreshSavedChats();
    }
  }

  function logoutWithPrivateCleanup() {
    forgetAttempt();
    forgetProductAttempt();
    onLogout();
  }

  function draftCustomerReply(customerId) {
    if (pendingAttempt || productAttempt) {
      setNotice('Retry or discard the saved request before replying to another customer.');
      return;
    }
    if (!/^[a-f0-9]{32}$/i.test(customerId)) return;
    setMessage(`Reply to customer ${customerId}: `);
    composerRef.current?.focus();
  }

  async function submitOwnerMessage(rawText) {
    const text = rawText.trim();
    if (/^(?:add|create|publish)\s+(?:new\s+)?product(?:\b|\s)/i.test(text)) {
      if (pendingAttempt) {
        setNotice('Retry or discard the uncertain chat request before starting a product publish.');
        return;
      }
      setProductOpen(true);
      setMessage('');
      setProductNotice('Choose the photo, name, PKR price and starting stock in the product form below.');
      return;
    }
    const command = directCommand(text);
    if (!token || !text || busy || loadingHistory || loadingPending || (pendingReview && !command)) return;
    if (productAttempt) { setProductOpen(true); setProductNotice('Retry or discard the uncertain product publish before sending another chat action.'); return; }
    if (pendingAttempt && ((pendingAttempt.text && pendingAttempt.text !== text)
        || pendingAttempt.conversationId !== conversationId)) {
      setNotice('A previous request may already have changed saved data or queued a customer reply. Retry the exact saved message first.');
      return;
    }
    const attempt = pendingAttempt || { id: makeId(), text, conversationId,
      reviewAgents: !command && reviewAgentDrafts };
    if (!pendingAttempt) rememberAttempt(attempt);
    historyRevision.current += 1;
    const ownerId = `owner-${attempt.id}`;
    const ownerItem = { id: ownerId, who: 'owner', text, at: new Date().toISOString() };
    setMessages((items) => items.some((item) => item.id === ownerId) ? items : [...items, ownerItem]);
    setMessage('');
    setNotice('');
    setBusy(true);
    try {
      const data = await sendOwnerRequest({ token, message: text,
        conversationId: attempt.conversationId, reviewAgents: attempt.reviewAgents,
        clientRequestId: attempt.id });
      forgetAttempt();
      if (data.conversation_id && data.conversation_id !== conversationId) {
        justCreatedConversation.current = data.conversation_id;
        try { sessionStorage.setItem(conversationKey(session.owner.id), data.conversation_id); } catch { /* Storage is optional. */ }
        setConversationId(data.conversation_id);
      }
      setTraceRevision((revision) => revision + 1);
      if (data.pending_review) {
        setPendingReview(data.pending_review);
      } else {
        if (!command) setPendingReview(null);
        setMessages((items) => [...items, { ...replyMessage(data), id: `reply-${attempt.id}` }]);
        setApprovalsRevision((revision) => revision + 1);
      }
      setOrderQueueRevision((revision) => revision + 1);
    } catch (error) {
      setMessage(text);
      setNotice(`Request result is uncertain: ${error.message}. Retry the exact saved request using the same reference below before changing the message.`);
    } finally {
      setBusy(false);
      refreshSavedChats();
    }
  }

  function send(event) {
    event.preventDefault();
    void submitOwnerMessage(message);
  }

  return (
    <div className={`app-shell owner-shell owner-view--${settingsOpen ? 'settings' : page}`}>
      <a className="skip-link" href="#owner-content">Skip to workspace</a>
      <header className="site-header">
        <Brand />
        <div className="site-header__links"><a className="button button--quiet" href="/" target="_blank" rel="noopener noreferrer">View customer shop ↗</a><span className="header-context">Owner workspace</span></div>
      </header>

      <main className="workspace" id="owner-content">

        {page !== 'inbox' && ownerHandoverCount > 0 && <div className="owner-handover-notice" role="status">{ownerHandoverCount} customer {ownerHandoverCount === 1 ? 'conversation needs' : 'conversations need'} owner attention. <button type="button" onClick={() => navigate('inbox')}>Open customer inbox</button></div>}
        <section className="intro" aria-labelledby="page-title">
          <div className="eyebrow">{settingsOpen ? 'WORKSPACE / SETTINGS' : page === 'overview' ? 'WORKSPACE / OVERVIEW' : page === 'products' ? 'COMMERCE / CATALOGUE' : page === 'inbox' ? 'CUSTOMER CONVERSATIONS' : page === 'orders' ? 'ORDER MANAGEMENT' : page === 'activity' ? 'AUTOMATIC COORDINATION' : 'AGENT ORCHESTRATION'}</div>
          <h1 id="page-title">{settingsOpen ? 'Settings & connections' : page === 'overview' ? 'Business overview' : page === 'products' ? 'Products & inventory' : page === 'inbox' ? 'Talk with your customers.' : page === 'orders' ? 'Manage your orders.' : page === 'activity' ? 'See what your agents noticed.' : 'Ask your business a question.'}</h1>
          <p>{page === 'overview' && !settingsOpen ? 'Your daily starting point for customers, commerce and operations.' : page === 'products' && !settingsOpen ? 'A dedicated space for your catalogue, product media and stock.' : settingsOpen ? 'Update your business profile and choose the agents available to answer owner requests.' : page === 'inbox' ? 'See web customer requests and live WhatsApp messages when connected, and take over conversations.' : page === 'orders' ? 'Manage products and customer requests, check risk holds and review return requests.' : page === 'activity' ? 'Follow real order and stock events from the saved ledger through the orchestrator.' : 'Ask for orders or customer complaints, decide an exact pending order, and reply to a customer from this chat.'}</p>
        </section>

        <div className="workspace-grid">
          <aside className="side-panel owner-sidebar" aria-label="Owner account">
            <div className="owner-sidebar__label">WORKSPACE</div>
            <nav className="owner-navigation" aria-label="Owner workspace navigation">
              {[['overview','Overview'],['assistant','Owner chat'],['inbox','Customer inbox'],['products','Products & inventory'],['orders','Orders'],['activity','Agent activity'],['settings','Settings & team']].map(([id,label]) => <button key={id} type="button" disabled={busy || savingSettings} aria-current={(settingsOpen ? id === 'settings' : page === id) ? 'page' : undefined} onClick={() => navigate(id)}><UiIcon name={id} /><span>{label}</span>{id === 'inbox' && ownerHandoverCount > 0 && <span className="nav-count">{ownerHandoverCount}</span>}</button>)}
            </nav>
            <a className="sidebar-shop-link" href="/" target="_blank" rel="noopener noreferrer"><UiIcon name="shop" />View customer shop<UiIcon name="external" size={15} /></a>
            <div className="sidebar-divider" />

            <div className="panel-label">SIGNED IN</div>
            <h2>{session.owner.business_name}</h2>
            <p>{session.owner.name}<br />{session.owner.email}</p>
            <button className="button button--secondary" type="button" onClick={logoutWithPrivateCleanup} disabled={busy || savingSettings}>Log out</button>
            <div className="connection-status" role="status"><span className="status-dot status-dot--set" />Owner account active</div>
            <div className="sidebar-divider" />
            <div className="owner-saved-chats" hidden={settingsOpen || page !== 'assistant'}><OwnerChatList
              conversations={savedChats}
              activeId={conversationId}
              loading={savedChatsLoading}
              error={savedChatsError}
              hasMore={savedChatsHasMore}
              busy={busy || renamingChat}
              onOpen={(id) => { if (pendingAttempt || productAttempt) setNotice('Retry or discard your saved request before switching chats.'); else if (!busy && !renamingChat && id !== conversationId) changeConversation(id); }}
              onNew={resetConversation}
              onRetry={refreshSavedChats}
              onLoadMore={() => setSavedChatsOffset(savedChatsNextOffset)}
              onRename={renameConversation}
            /></div>
          </aside>

          <section className="chat-panel" aria-label={settingsOpen ? 'Settings' : page === 'overview' ? 'Today’s workspace' : page === 'products' ? 'Products & inventory' : page === 'overview' ? 'Business overview' : page === 'products' ? 'Products & inventory' : page === 'assistant' ? 'Owner chat' : page === 'inbox' ? 'Customer inbox' : page === 'orders' ? 'Orders' : 'Agent activity'}>
            <div className="chat-header">
              <div><div className="panel-label">{settingsOpen ? 'ACCOUNT SETUP' : page === 'overview' ? 'YOUR BUSINESS AT A GLANCE' : page === 'products' ? 'CATALOGUE' : page === 'inbox' ? 'CUSTOMER SUPPORT' : page === 'orders' ? 'COMMERCE' : page === 'activity' ? 'EVENT HISTORY' : 'OWNER CHAT'}</div><h2>{settingsOpen ? 'Settings' : page === 'overview' ? 'Today’s workspace' : page === 'products' ? 'Products & inventory' : page === 'inbox' ? 'Inbox' : page === 'orders' ? 'Orders' : page === 'activity' ? 'Agent activity' : 'Orchestrator'}</h2></div>
              <div className="chat-header__actions">
                <button className="button button--quiet" type="button" onClick={() => navigate(settingsOpen ? page : 'settings')} disabled={busy || savingSettings}>{settingsOpen ? 'Back to workspace' : 'Settings'}</button>
                {!settingsOpen && page === 'assistant' && conversationId && <button className="button button--quiet" type="button" aria-expanded={traceOpen} onClick={() => setTraceOpen((open) => !open)}>{traceOpen ? 'Hide trace' : 'Agent trace'}</button>}
                {!settingsOpen && page === 'assistant' && <button className="button button--quiet" type="button" onClick={() => { if (pendingAttempt) { setNotice('Retry or discard the uncertain chat request before starting a product publish.'); return; } setProductOpen(true); setProductNotice(''); }} disabled={busy || savingSettings} aria-expanded={productOpen}>Add product with photo</button>}
                {!settingsOpen && page === 'assistant' && <button className="button button--quiet" type="button" onClick={resetConversation} disabled={busy || renamingChat}>New chat</button>}
              </div>
            </div>
            {!settingsOpen && page === 'overview' ? <OwnerOverview name={session.owner.name} orderCount={orderCount} riskCount={orderCount === null ? null : riskOrders.length} attentionCount={ownerHandoverCount} onNavigate={navigate} /> : settingsOpen ? <SettingsPanel token={token} onProfileSaved={onProfileSaved} onSavingChange={setSavingSettings} onPasswordChanged={logoutWithPrivateCleanup} /> : page === 'inbox' ? <ConversationsPage token={token} /> : (page === 'orders' || page === 'products') ? <OrdersPage token={token} view={page} /> : page === 'activity' ? <AgentActivityPage token={token} /> : <>
              {notice && <div className="notice" role="alert">{notice}</div>}
              {traceOpen && <AgentTracePanel events={traceEvents} loading={traceLoading} error={traceError} checkpointRuns={checkpointRuns} checkpointLoading={checkpointLoading} checkpointError={checkpointError} />}
              <div className="chat-messages" aria-live="polite" aria-busy={busy || loadingHistory || loadingPending || approvalsLoading}>
              {loadingHistory && <div className="loading">Loading saved conversation…</div>}
              {loadingPending && !loadingHistory && <div className="loading" role="status">Checking saved agent reviews…</div>}
              {!loadingHistory && !loadingPending && messages.length === 0 && !pendingReview && !approvals.length && (
                <div className="empty-chat">
                  <div className="empty-chat__icon"><UiIcon name="assistant" size={25} /></div>
                  <h3>What would you like to know?</h3>
                  <p>Ask how many orders arrived, see pending approvals or complaints, and reply to a customer here.</p>
                  <div className="prompt-list">
                    {EXAMPLES.map((example) => <button type="button" key={example} onClick={() => setMessage(example)}>{example}<span aria-hidden="true">↗</span></button>)}
                  </div>
                </div>
              )}
              {messages.map((item) => <ChatMessage key={item.id} item={item} onReplyToCustomer={draftCustomerReply} />)}
              {pendingReview?.request && !(messages.at(-1)?.who === 'owner' && messages.at(-1).text === pendingReview.request) && (
                <ChatMessage item={{ id: 'pending-request', who: 'owner', text: pendingReview.request }} />
              )}
              {pendingReview && <OwnerReviewCard review={pendingReview} busy={busy || loadingPending || loadingHistory} onDecide={decideReview} />}
              {approvalsLoading && !loadingHistory && <div className="loading" role="status">Checking business action approvals…</div>}
              {approvalsError && <div className="owner-action-list__error" role="alert">Could not load business actions: {approvalsError} <button type="button" onClick={() => setApprovalsRevision((revision) => revision + 1)}>Retry</button></div>}
              {approvals.length > 0 && <section className="owner-action-list" aria-label="Business action decisions">
                <div className="owner-action-list__heading"><h3>Business action approvals</h3><button type="button" onClick={() => setApprovalsRevision((revision) => revision + 1)} disabled={approvalsLoading || busy}>Refresh status</button></div>
                {approvals.map((approval) => <OwnerActionApprovalCard key={approval.id} approval={approval} busy={busy || loadingPending || loadingHistory || approvalsLoading || Boolean(pendingReview)} onDecide={decideApproval} />)}
              </section>}
              {orderCount !== null && <section className="owner-chat-order-queue" aria-label="Pending order approvals">
                <div className="owner-chat-order-queue__heading"><span>{orderCount} saved {orderCount === 1 ? 'order' : 'orders'} · {riskOrders.length} awaiting risk approval</span><button type="button" onClick={() => setOrderQueueOpen((open) => !open)} aria-expanded={orderQueueOpen}>{orderQueueOpen ? 'Hide' : 'Review here'}</button></div>
                {orderQueueOpen && <div className="owner-chat-order-queue__items">{riskOrders.length === 0 ? <p>No orders currently awaiting fraud-risk approval.</p> : riskOrders.slice(0, 10).map((order) => <div className="owner-chat-order-queue__item" key={order.id}><div><strong>{order.id}</strong><small>Risk {order.risk_score}/100 · {(order.risk_reasons || []).join('; ')}</small></div><button type="button" className="button button--primary" disabled={busy || loadingHistory || loadingPending || !!pendingAttempt} onClick={() => submitOwnerMessage(`Approve order ${order.id}`)}>Approve</button><button type="button" className="button button--quiet" disabled={busy || loadingHistory || loadingPending || !!pendingAttempt} onClick={() => submitOwnerMessage(`Reject order ${order.id}`)}>Reject</button></div>)}</div>}
              </section>}
              {busy && <div className="loading" role="status">{decidingApprovalId ? 'Confirming the owner action…' : 'Coordinating available agents…'}</div>}
              <div ref={bottomRef} />
              </div>
              {(productOpen || productAttempt) && <form className="owner-chat-product" onSubmit={publishProduct}>
                <div className="owner-chat-product__header"><div><strong>Publish a product with a photo</strong><p>Name and photo need an explicit price and starting stock before customers can see the product.</p></div><button type="button" className="button button--quiet" onClick={() => setProductOpen(false)} disabled={busy || !!productAttempt}>Close</button></div>
                {productNotice && <p role="alert" className="owner-chat-product__notice">{productNotice}</p>}
                {productAttempt && <p role="status" className="owner-chat-product__retry">A publish may already have succeeded. Check the customer shop, then retry with the exact same name, price, stock and photo. After a reload, reselect the same file; no photo is saved in this browser's session storage.</p>}
                <div className="owner-chat-product__fields">
                  <label>Product name<input type="text" maxLength="100" value={productName} onChange={(event) => setProductName(event.target.value)} placeholder="e.g. Handmade tote bag" disabled={busy || !!productAttempt?.original} required /></label>
                  <label>Price (PKR)<input type="text" inputMode="decimal" value={productPrice} onChange={(event) => setProductPrice(event.target.value)} placeholder="e.g. 1200.00" disabled={busy || !!productAttempt?.original} required /></label>
                  <label>Starting stock<input type="number" min="0" max="1000000" step="1" value={productStock} onChange={(event) => setProductStock(event.target.value)} placeholder="e.g. 10" disabled={busy || !!productAttempt?.original} required /></label>
                  <label>Product photo<input ref={productImageInputRef} type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => { setProductImage(event.target.files?.[0] || null); setProductNotice(''); }} disabled={busy || !!productAttempt?.original} required={!productAttempt?.original} /></label>
                </div>
                {productImage && <small>{productImage.name} · {(productImage.size / 1024 / 1024).toFixed(2)} MB</small>}
                <div className="owner-chat-product__buttons"><button className="button button--primary" type="submit" disabled={busy || !!pendingAttempt || loadingHistory || loadingPending}>{busy ? 'Publishing…' : productAttempt ? 'Retry same product' : 'Publish to customer shop'}</button>
                  {productAttempt && <button className="button button--quiet" type="button" disabled={busy} onClick={() => { if (window.confirm('The product may already be published. Check the customer shop before discarding this retry reference. Discard?')) { forgetProductAttempt(); setProductNotice('Retry reference discarded. Check the customer shop before publishing this product again.'); } }}>Discard retry reference</button>}
                </div>
              </form>}
              <form className="composer" onSubmit={send}>
              <label htmlFor="owner-message">Your request or exact customer/order action</label>
              {pendingAttempt && <div className="owner-chat-attempt" role="status"><p>{pendingAttempt.text ? 'A previous send may have succeeded. Retry its exact message in this same chat before starting a different one.' : 'A previous send may have succeeded. Reopen the same chat and re-enter the exact message to retry its saved reference; private text was not saved on this device. Check chat history or customer inbox before discarding it.'}</p><button type="button" className="button button--secondary" disabled={busy || (!pendingAttempt.text && !message.trim())} onClick={() => submitOwnerMessage(pendingAttempt.text || message)}>Retry saved reference</button><button type="button" className="button button--quiet" disabled={busy} onClick={() => { if (window.confirm('This message may already have changed an order or queued a customer reply. Check its status before sending a different request. Discard only the local retry reference?')) { forgetAttempt(); setNotice('Retry reference discarded. Check the order or customer conversation before sending again.'); } }}>Discard retry copy</button></div>}
              <div className="composer__row">
                <textarea id="owner-message" ref={composerRef} rows="2" maxLength="2000" value={message} onChange={(event) => setMessage(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); if (!busy && !loadingHistory && !loadingPending && (!pendingReview || directCommand(message.trim()))) event.currentTarget.form?.requestSubmit(); } }} placeholder="How many orders arrived? Show agent status. Enable Customer & Commerce agent…" disabled={busy || loadingHistory || loadingPending} />
                <button type="submit" className="button button--primary" disabled={!message.trim() || busy || !!productAttempt || loadingHistory || loadingPending || (Boolean(pendingReview) && !directCommand(message.trim()))}>Send <span aria-hidden="true">↗</span></button>
              </div>
              <div className="composer__hint">{pendingReview ? 'Finish the agent review to resume normal questions; an exact order decision or customer reply can still be sent here.' : 'Enter to send · Shift+Enter for a new line · Use the exact order, product or customer conversation ID shown above'}</div>
              <label className="owner-chat-review-toggle"><input type="checkbox" checked={reviewAgentDrafts} disabled={busy || Boolean(pendingAttempt)} onChange={(event) => setReviewAgentDrafts(event.target.checked)} /> Pause agent drafts for review (demo). Leave off for immediate answers; explicit stock updates and other business actions use their own checks.</label>
              </form>
            </>}
          </section>
        </div>
      </main>
    </div>
  );
}
