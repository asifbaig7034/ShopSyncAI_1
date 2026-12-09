import Brand from '../../components/Brand.jsx';
import { useEffect, useRef, useState } from 'react';
import ProductReviews from './ProductReviews.jsx';
import './storefront.css';
import {
  cancelStorefrontOrder, confirmStorefrontCheckout, createStorefrontCheckoutDraft,
  discardStorefrontDraft, editStorefrontDraft,
  getStorefront, getStorefrontConversation, getStorefrontCustomer, getStorefrontOrders,
  loginStorefrontCustomer, logoutStorefrontCustomer, endStorefrontSession, productMediaUrl,
  requestStorefrontOrder, requestStorefrontReturn, sendStorefrontAssistantMessage, signupStorefrontCustomer,
  startStorefrontSession, requestCustomerPasswordReset, confirmCustomerPasswordReset,
} from '../../api/client.js';
import { COUNTRY_OPTIONS, internationalContactPhone, searchCountryCodes } from './phoneCountry.js';

const ACCOUNT_KEY = 'shopsync-customer-account-v1';
const GUEST_KEY = 'shopsync-customer-session-v1';
const PENDING_ORDER_KEY = 'shopsync-customer-pending-order-v1';
const DRAFT_REPLACEMENT_KEY = 'shopsync-customer-draft-replacement-v1';
const makeId = () => globalThis.crypto?.randomUUID?.()
  || `request-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const money = (cents) => `PKR ${(Number(cents || 0) / 100).toLocaleString('en-PK', {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
})}`;
const paymentLabel = (payment) => ({ COD: 'Cash on delivery', BANK_TRANSFER: 'Bank transfer',
  cash_on_delivery: 'Cash on delivery', bank_transfer: 'Bank transfer' })[payment] || payment || '—';
const orderStatusLabel = (status) => ({ DRAFT: 'Awaiting confirmation', RISK_HOLD: 'Awaiting owner review',
  CONFIRMED: 'Confirmed', SHIPPED: 'Shipped', CANCELLED: 'Cancelled', REJECTED: 'Rejected',
  RETURNED: 'Returned', REFUNDED: 'Refunded' })[status] || status || 'Pending';
function draftConfirmationMessage(order) {
  if (order.confirmation_channel === 'browser') {
    return 'Review the saved product, total, delivery address and payment preference above. Confirm this order below to run its risk check; no stock or sale is booked until you confirm.';
  }
  if (order.confirmation_delivery_status === 'failed'
      || ['failed', 'uncertain', 'expired', 'needs_reconciliation'].includes(order.whatsapp_confirmation_status)
      || (order.confirmation_expires_at && Date.parse(order.confirmation_expires_at) <= Date.now())) {
    return 'The WhatsApp prompt could not be verified. Replace this draft with fresh consent, or contact the owner. Do not confirm an old message.';
  }
  if (['queued', 'sending'].includes(order.whatsapp_confirmation_status)) {
    return 'Your confirmation message is being sent. Do not reply YES until you receive and review the latest order details.';
  }
  return 'Check your latest WhatsApp confirmation message and reply YES only if every detail is correct. Stock and payment are not booked yet.';
}

function savedCustomer() {
  try {
    const result = JSON.parse(sessionStorage.getItem(ACCOUNT_KEY) || 'null');
    if (result?.access_token && result?.customer_id
        && Date.parse(result.expires_at) > Date.now()) {
      // An account never inherits another visitor's session or conversation.
      sessionStorage.removeItem(GUEST_KEY);
      return result;
    }
    if (result) {
      sessionStorage.removeItem(PENDING_ORDER_KEY);
      sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY);
      sessionStorage.removeItem(GUEST_KEY);
    }
    sessionStorage.removeItem(ACCOUNT_KEY);
  } catch { /* Some browsers block optional session storage. */ }
  return null;
}

function savedGuestSession() {
  try {
    const result = JSON.parse(sessionStorage.getItem(GUEST_KEY) || 'null');
    if (result?.access_token && /^visitor-[a-f0-9]+$/.test(result.customer_id)
        && Date.parse(result.expires_at) > Date.now()) return result;
    sessionStorage.removeItem(GUEST_KEY);
    if (result) {
      sessionStorage.removeItem(PENDING_ORDER_KEY);
      sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY);
    }
  } catch { /* Optional storage. */ }
  return null;
}

function savedPendingOrder(customerId) {
  try {
    const attempt = JSON.parse(sessionStorage.getItem(PENDING_ORDER_KEY) || 'null');
    const body = attempt?.body;
    if (attempt?.customer_id === customerId
        && typeof body?.external_id === 'string' && body.external_id.length >= 8
        && Array.isArray(body.items) && body.items.length >= 1 && body.items.length <= 5
        && body.items.every((item) => typeof item.product_id === 'string'
          && Number.isSafeInteger(item.quantity) && item.quantity >= 1 && item.quantity <= 10)
        && typeof body.contact_phone === 'string' && typeof body.delivery_address === 'string'
        && ['cash_on_delivery', 'bank_transfer'].includes(body.payment_preference)) return attempt;
    // A saved request must never cross from one customer account to another.
    sessionStorage.removeItem(PENDING_ORDER_KEY);
  } catch {
    try { sessionStorage.removeItem(PENDING_ORDER_KEY); } catch { /* Optional storage. */ }
  }
  return null;
}

function savedDraftReplacement(customerId) {
  try {
    const attempt = JSON.parse(sessionStorage.getItem(DRAFT_REPLACEMENT_KEY) || 'null');
    const body = attempt?.body;
    if (attempt?.customer_id === customerId && /^[A-F0-9]{16}$/.test(attempt.order_id)
        && typeof attempt.fingerprint === 'string'
        && typeof body?.external_id === 'string' && body.external_id.length >= 8
        && Array.isArray(body.items) && body.items.length >= 1 && body.items.length <= 5
        && body.items.every((item) => typeof item.product_id === 'string'
          && Number.isSafeInteger(item.quantity) && item.quantity >= 1 && item.quantity <= 10)
        && typeof body.delivery_address === 'string'
        && ['cash_on_delivery', 'bank_transfer'].includes(body.payment_preference)
        && body.whatsapp_confirmation_opt_in === true) return attempt;
    sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY);
  } catch {
    try { sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY); } catch { /* Optional storage. */ }
  }
  return null;
}

function timeOf(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

const SHOP_SECTIONS = ['storefront-products', 'customer-account', 'storefront-cart', 'storefront-orders', 'storefront-conversation'];
const SHOP_SECTION_NAMES = { 'storefront-products': 'Products', 'customer-account': 'Your account', 'storefront-cart': 'Your cart', 'storefront-orders': 'Your orders', 'storefront-conversation': 'Messages' };
export default function CustomerStorefront() {
  const [shopSection, setShopSection] = useState(() => SHOP_SECTIONS.includes(window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'storefront-products');
  function openShopSection(section) {
    setShopSection(section);
    window.location.hash = section;
    requestAnimationFrame(() => window.scrollTo({ top: 0, behavior: 'instant' }));
  }
  useEffect(() => {
    const sync = () => {
      const hash = window.location.hash.slice(1);
      if (SHOP_SECTIONS.includes(hash)) setShopSection(hash);
      else if (hash.startsWith('storefront-product-')) setShopSection('storefront-products');
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, []);
  const [catalogue, setCatalogue] = useState(null);
  const [catalogueError, setCatalogueError] = useState('');
  const [reviewRefreshRevision, setReviewRefreshRevision] = useState(0);
  const [customer, setCustomer] = useState(savedCustomer);
  const [customerVerified, setCustomerVerified] = useState(false);
  const [accountRetryRevision, setAccountRetryRevision] = useState(0);
  const [guestSession, setGuestSession] = useState(() => customer?.access_token ? null : savedGuestSession());
  const [guestVerified, setGuestVerified] = useState(false);
  const [conversation, setConversation] = useState(null);
  const [orders, setOrders] = useState([]);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [ordersError, setOrdersError] = useState('');
  const [orderDecision, setOrderDecision] = useState(null);
  const [returnDraft, setReturnDraft] = useState(null);
  const [editingOrderId, setEditingOrderId] = useState('');
  const [cart, setCart] = useState({});
  const [pendingOrder, setPendingOrder] = useState(null);
  const [replacementAttempt, setReplacementAttempt] = useState(null);
  const [replacementRejected, setReplacementRejected] = useState(false);
  const [selectedProductId, setSelectedProductId] = useState('');
  const [selectedQuantity, setSelectedQuantity] = useState('1');
  const [contactPhone, setContactPhone] = useState('');
  const [phoneCountry, setPhoneCountry] = useState('PK');
  const [countrySearch, setCountrySearch] = useState('');
  const [countryMenuOpen, setCountryMenuOpen] = useState(false);
  const [deliveryAddress, setDeliveryAddress] = useState('');
  const [paymentPreference, setPaymentPreference] = useState('cash_on_delivery');
  const [note, setNote] = useState('');
  const [message, setMessage] = useState('');
  const [complaintMessage, setComplaintMessage] = useState('');
  const [whatsappOptIn, setWhatsappOptIn] = useState(false);
  const [fieldErrors, setFieldErrors] = useState({ phone: '', address: '' });
  const [authMode, setAuthMode] = useState('login');
  const [authForm, setAuthForm] = useState({ name: '', email: '', password: '' });
  const [authBusy, setAuthBusy] = useState(false);
  const [recoveryCode, setRecoveryCode] = useState('');
  const [confirmAuthPassword, setConfirmAuthPassword] = useState('');
  const [authNotice, setAuthNotice] = useState('');
  const [authError, setAuthError] = useState('');
  const [selectedImage, setSelectedImage] = useState(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadingThread, setLoadingThread] = useState(false);
  const requestInFlight = useRef(false);
  const authEpoch = useRef(0);
  const pendingMessageId = useRef('');
  const pendingComplaintId = useRef('');
  const pendingOrderRequest = useRef(null);
  const draftReplacement = useRef(null);
  const messageInput = useRef(null);
  const emailInput = useRef(null);
  const phoneInput = useRef(null);
  const addressInput = useRef(null);
  const previewDialog = useRef(null);
  const threadBox = useRef(null);
  const seenThreadMessage = useRef({ customerId: '', messageId: '' });

  async function refreshOrderHistory(token, epoch = authEpoch.current) {
    const result = await getStorefrontOrders(token);
    if (epoch !== authEpoch.current) return;
    setOrders(Array.isArray(result.orders) ? result.orders : []);
    setOrdersError('');
  }

  async function refreshProducts() {
    try {
      const result = await getStorefront();
      setCatalogue(result);
      setReviewRefreshRevision((current) => current + 1);
      setCatalogueError('');
    } catch (cause) {
      setCatalogueError(cause.message);
    }
  }

  useEffect(() => {
    let active = true;
    getStorefront().then((result) => { if (active) setCatalogue(result); })
      .catch((cause) => { if (active) setCatalogueError(cause.message); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!customer?.access_token) return undefined;
    let active = true;
    let reading = false;
    const epoch = authEpoch.current;
    let timer;
    const refreshThread = async () => {
      if (requestInFlight.current || reading) return;
      reading = true;
      try {
        const result = await getStorefrontConversation(customer.access_token);
        if (active && epoch === authEpoch.current && !requestInFlight.current) {
          setConversation(result.conversation || null);
          setLoadingThread(false);
        }
      } catch (cause) {
        if (!active || epoch !== authEpoch.current) return;
        if (cause.status === 401) {
          clearPrivate();
          setAuthError('Your customer session ended. Sign in again to see your history.');
        } else setError(cause.message);
        setLoadingThread(false);
      } finally { reading = false; }
    };
    const verifyAndLoad = async () => {
      try {
        // A tab may contain an old or stale token. Validate its account before
        // showing saved personal details or fetching previous messages.
        const profile = await getStorefrontCustomer(customer.access_token);
        if (!active || epoch !== authEpoch.current) return;
        if (profile.customer_id !== customer.customer_id) {
          clearPrivate();
          setAuthError('Please sign in again to see your own messages.');
          return;
        }
        setCustomer((current) => current?.access_token === customer.access_token
          ? { ...current, customer_name: profile.customer_name, email: profile.email } : current);
        setCustomerVerified(true);
        const saved = savedPendingOrder(profile.customer_id);
        pendingOrderRequest.current = saved;
        setPendingOrder(saved);
        const replacement = savedDraftReplacement(profile.customer_id);
        draftReplacement.current = replacement;
        setReplacementAttempt(replacement);
        setLoadingThread(true);
        await refreshThread();
        if (active && epoch === authEpoch.current) timer = window.setInterval(refreshThread, 2000);
      } catch (cause) {
        if (!active || epoch !== authEpoch.current) return;
        if (cause.status === 401) {
          clearPrivate();
          setAuthError('Your customer session ended. Sign in again to see your history.');
        } else {
          // Keep a valid-looking account quarantined until it can be verified.
          // Network failure must never silently switch this tab to a visitor.
          setAuthError(`Account could not be verified: ${cause.message}. Retry when the backend is ready.`);
        }
        setLoadingThread(false);
      }
    };
    verifyAndLoad();
    return () => { active = false; window.clearInterval(timer); };
  }, [customer?.access_token, accountRetryRevision]);

  useEffect(() => {
    if (customer?.access_token || !guestSession?.access_token) return undefined;
    let active = true;
    let reading = false;
    const epoch = authEpoch.current;
    const refreshGuestThread = async () => {
      if (requestInFlight.current || reading) return;
      reading = true;
      try {
        // Validate the opaque visitor session before revealing its messages.
        const result = await getStorefrontConversation(guestSession.access_token);
        if (!active || epoch !== authEpoch.current || requestInFlight.current) return;
        setGuestVerified(true);
        setConversation(result.conversation || null);
        const saved = savedPendingOrder(guestSession.customer_id);
        pendingOrderRequest.current = saved;
        setPendingOrder(saved);
        const replacement = savedDraftReplacement(guestSession.customer_id);
        draftReplacement.current = replacement;
        setReplacementAttempt(replacement);
        setLoadingThread(false);
      } catch (cause) {
        if (!active || epoch !== authEpoch.current) return;
        if (cause.status === 401) {
          clearPrivate();
          setError('Your visitor session expired. Previous messages require that original session; start a new request if needed.');
        } else setError(cause.message);
        setLoadingThread(false);
      } finally { reading = false; }
    };
    setLoadingThread(true);
    refreshGuestThread();
    const timer = window.setInterval(refreshGuestThread, 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [guestSession?.access_token, customer?.access_token]);

  useEffect(() => {
    const session = customerVerified ? customer : guestVerified ? guestSession : null;
    if (!session?.access_token) return undefined;
    let active = true;
    let reading = false;
    const epoch = authEpoch.current;
    const refresh = async () => {
      if (reading || requestInFlight.current) return;
      reading = true;
      try {
        const result = await getStorefrontOrders(session.access_token);
        if (!active || epoch !== authEpoch.current) return;
        setOrders(Array.isArray(result.orders) ? result.orders : []);
        setOrdersError('');
      } catch (cause) {
        if (!active || epoch !== authEpoch.current) return;
        if (cause.status === 401) {
          clearPrivate();
          setError('Your private customer session ended. Sign in or start a new visitor session.');
        } else setOrdersError(cause.message);
      } finally {
        reading = false;
        if (active && epoch === authEpoch.current) setOrdersLoading(false);
      }
    };
    setOrdersLoading(true);
    void refresh();
    const timer = window.setInterval(refresh, 6000);
    return () => { active = false; window.clearInterval(timer); };
  }, [customer?.access_token, customerVerified, guestSession?.access_token, guestVerified]);

  useEffect(() => {
    const dialog = previewDialog.current;
    if (selectedImage && !dialog?.open) dialog?.showModal();
    if (!selectedImage && dialog?.open) dialog.close();
  }, [selectedImage]);

  useEffect(() => {
    const customerId = customerVerified ? customer?.customer_id
      : guestVerified ? guestSession?.customer_id : null;
    const lastMessage = conversation?.messages?.at(-1);
    const previous = seenThreadMessage.current;
    if (!customerId || !lastMessage) {
      seenThreadMessage.current = { customerId: '', messageId: '' };
      return;
    }
    if (previous.customerId === customerId && previous.messageId === lastMessage.id) return;
    const box = threadBox.current;
    if (box && (previous.customerId !== customerId
      || box.scrollHeight - box.scrollTop - box.clientHeight < 100
      || ['owner', 'system'].includes(lastMessage.role))) {
      // An owner reply or order-status update should be visible as soon as
      // this private thread refreshes, even if older messages filled it.
      box.scrollTop = box.scrollHeight;
    }
    seenThreadMessage.current = { customerId, messageId: lastMessage.id };
  }, [conversation?.messages, customer?.customer_id, customerVerified,
    guestSession?.customer_id, guestVerified]);

  function clearPrivate() {
    authEpoch.current += 1;
    setCustomer(null);
    setCustomerVerified(false);
    clearGuestSession();
    setConversation(null);
    setOrders([]);
    setOrdersLoading(false);
    setOrdersError('');
    setOrderDecision(null);
    setReturnDraft(null);
    setEditingOrderId('');
    draftReplacement.current = null;
    setReplacementAttempt(null);
    setReplacementRejected(false);
    setCart({});
    setSelectedProductId('');
    setSelectedQuantity('1');
    setContactPhone('');
    setPhoneCountry('PK');
    setCountrySearch('');
    setCountryMenuOpen(false);
    setDeliveryAddress('');
    setPaymentPreference('cash_on_delivery');
    setNote('');
    setMessage('');
    setComplaintMessage('');
    setWhatsappOptIn(false);
    setFieldErrors({ phone: '', address: '' });
    setLoadingThread(false);
    setAuthForm({ name: '', email: '', password: '' });
    setRecoveryCode('');
    setConfirmAuthPassword('');
    setAuthNotice('');
    setAuthError('');
    pendingMessageId.current = '';
    pendingComplaintId.current = '';
    forgetPendingOrder();
    try { sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY); } catch { /* Optional. */ }
    try { sessionStorage.removeItem(ACCOUNT_KEY); } catch { /* Optional. */ }
  }

  function clearGuestSession() {
    setGuestSession(null);
    setGuestVerified(false);
    setConversation(null);
    setOrders([]);
    setOrdersLoading(false);
    setOrdersError('');
    setLoadingThread(false);
    try { sessionStorage.removeItem(GUEST_KEY); } catch { /* Optional storage. */ }
  }

  async function ensureVisitor() {
    if (customer?.access_token) {
      if (!customerVerified) throw new Error('Your customer account is still being checked. Try again shortly.');
      return customer;
    }
    if (guestSession?.access_token) return guestSession;
    const issued = await startStorefrontSession();
    if (!issued?.access_token || !/^visitor-[a-f0-9]+$/.test(issued.customer_id)) {
      throw new Error('Could not start a private visitor session. Please try again.');
    }
    setGuestSession(issued);
    setGuestVerified(true);
    try { sessionStorage.setItem(GUEST_KEY, JSON.stringify(issued)); } catch { /* Optional storage. */ }
    return issued;
  }

  function forgetPendingOrder() {
    pendingOrderRequest.current = null;
    setPendingOrder(null);
    try { sessionStorage.removeItem(PENDING_ORDER_KEY); } catch { /* Optional storage. */ }
  }

  function rememberDraftReplacement(attempt) {
    draftReplacement.current = attempt;
    setReplacementAttempt(attempt);
    setReplacementRejected(false);
    try { sessionStorage.setItem(DRAFT_REPLACEMENT_KEY, JSON.stringify(attempt)); } catch { /* Optional. */ }
  }

  function forgetDraftReplacement() {
    draftReplacement.current = null;
    setReplacementAttempt(null);
    setReplacementRejected(false);
    try { sessionStorage.removeItem(DRAFT_REPLACEMENT_KEY); } catch { /* Optional. */ }
  }

  function startDraftEdit(order) {
    if (requestInFlight.current || !order?.can_edit_draft) return;
    if (draftReplacement.current) {
      setError('A previous replacement may have reached the server. Retry its exact saved request before editing another draft.');
      return;
    }
    setEditingOrderId(order.id);
    setCart(Object.fromEntries((order.items || []).map((item) => [item.product_id, item.quantity])));
    setDeliveryAddress(order.delivery_address || '');
    setPaymentPreference(order.payment_method === 'BANK_TRANSFER' ? 'bank_transfer' : 'cash_on_delivery');
    setWhatsappOptIn(false);
    setNote('');
    setError('');
    setNotice('Update the cart, delivery address or payment preference, then replace this draft. An earlier WhatsApp YES/NO will no longer apply.');
    openShopSection('storefront-cart');
  }

  function stopDraftEdit() {
    setEditingOrderId('');
    setCart({});
    setDeliveryAddress('');
    setPaymentPreference('cash_on_delivery');
    setWhatsappOptIn(false);
    setNote('');
  }

  function performOrderAction(orderId, verb, reason = '') {
    const session = customerVerified ? customer : guestVerified ? guestSession : null;
    if (!session?.access_token || requestInFlight.current) return;
    const epoch = authEpoch.current;
    perform(async () => {
      const result = verb === 'confirm-browser'
        ? await confirmStorefrontCheckout(session.access_token, orderId)
        : verb === 'cancel'
        ? await cancelStorefrontOrder(session.access_token, orderId)
        : verb === 'discard'
          ? await discardStorefrontDraft(session.access_token, orderId)
          : await requestStorefrontReturn(session.access_token, orderId, verb, reason);
      if (epoch !== authEpoch.current) return;
      if (result?.order) setOrders((current) => current.map((row) => row.id === orderId ? result.order : row));
      setOrderDecision(null);
      setReturnDraft(null);
      if (editingOrderId === orderId) stopDraftEdit();
      setNotice(verb === 'confirm-browser'
        ? result.order?.status === 'RISK_HOLD'
          ? `Order ${orderId} is awaiting owner approval because its fraud score exceeded the threshold. No sale has been booked yet.`
          : result.order?.status === 'REJECTED'
            ? `Order ${orderId} was rejected after owner review. No sale was booked.`
          : `Order ${orderId} confirmed here. The fraud score did not exceed the owner approval threshold; no WhatsApp confirmation was sent.`
        : verb === 'discard' ? `Draft ${orderId} discarded. It can no longer be confirmed.`
        : verb === 'cancel' ? `Order ${orderId} cancelled. View the updated status below.`
          : `${verb === 'RETURN' ? 'Return' : 'Refund'} request saved for order ${orderId}. The owner will review it.`);
      // The owner/customer conversation may have a new, private order-status note.
      void refreshOrderHistory(session.access_token, epoch).catch(() => {});
      void getStorefrontConversation(session.access_token).then((thread) => {
        if (epoch === authEpoch.current) setConversation(thread.conversation || null);
      }).catch(() => {});
    });
  }

  function replaceDraft(order, request) {
    const session = customerVerified ? customer : guestVerified ? guestSession : null;
    if (!session?.access_token || requestInFlight.current) return;
    const fingerprint = JSON.stringify({ order_id: order.id, ...request });
    const previous = draftReplacement.current;
    if (previous && (previous.order_id !== order.id || previous.fingerprint !== fingerprint)) {
      setError('A previous replacement may already be processing. Retry that exact saved replacement before making another change.');
      return;
    }
    const attempt = previous || {
      customer_id: session.customer_id, order_id: order.id, fingerprint,
      body: { ...request, external_id: makeId() },
    };
    if (!previous) rememberDraftReplacement(attempt);
    performSavedReplacement(attempt);
  }

  function performSavedReplacement(attempt) {
    const session = customerVerified ? customer : guestVerified ? guestSession : null;
    if (!session?.access_token || session.customer_id !== attempt.customer_id || requestInFlight.current) return;
    const epoch = authEpoch.current;
    setReplacementRejected(false);
    perform(async () => {
      let result;
      try {
        result = await editStorefrontDraft(session.access_token, attempt.order_id, attempt.body);
      } catch (cause) {
        if (epoch === authEpoch.current && cause.status >= 400 && cause.status < 500) {
          // A definitive rejection followed by a fresh server read can prove
          // whether an edit may safely start with a different request key.
          try {
            const fresh = await getStorefrontOrders(session.access_token);
            if (epoch === authEpoch.current) {
              setOrders(Array.isArray(fresh.orders) ? fresh.orders : []);
              setReplacementRejected(true);
            }
          } catch { /* Keep the original exact retry until ownership can be checked. */ }
        }
        throw cause;
      }
      if (epoch !== authEpoch.current) return;
      stopDraftEdit();
      forgetDraftReplacement();
      forgetPendingOrder();
      setNotice(`Draft ${attempt.order_id} replaced with ${result.order?.id || 'a new order reference'}. Ignore the older WhatsApp YES/NO; review the new confirmation message before replying.`);
      void refreshOrderHistory(session.access_token, epoch).catch(() => {});
      if (result.conversation) setConversation(result.conversation);
      else void getStorefrontConversation(session.access_token).then((thread) => {
        if (epoch === authEpoch.current) setConversation(thread.conversation || null);
      }).catch(() => {});
    });
  }

  function rememberPendingOrder(attempt) {
    pendingOrderRequest.current = attempt;
    setPendingOrder(attempt);
    try { sessionStorage.setItem(PENDING_ORDER_KEY, JSON.stringify(attempt)); } catch { /* Optional storage. */ }
  }

  function promptSignIn(purpose = 'contact the owner and see your own history') {
    setAuthError(`Sign in or create an account to ${typeof purpose === 'string' ? purpose : 'contact the owner and see your own history'}.`);
    openShopSection('customer-account');
    window.setTimeout(() => emailInput.current?.focus(), 100);
  }

  function chooseAccountMode(mode) {
    if (authBusy || busy) return;
    setAuthMode(mode);
    setAuthForm((current) => ({ ...current, password: '' }));
    setRecoveryCode('');
    setConfirmAuthPassword('');
    setAuthError('');
    setAuthNotice('');
  }

  async function submitAccount(event) {
    event.preventDefault();
    if (authBusy || busy || requestInFlight.current || customer) return;
    setAuthBusy(true);
    setError('');
    setAuthError('');
    setNotice('');
    try {
      const email = authForm.email.trim();
      if (authMode === 'forgot') {
        await requestCustomerPasswordReset(email);
        setAuthMode('reset');
        setAuthForm((current) => ({ ...current, password: '' }));
        setAuthNotice('If a customer account uses this email, check your inbox for a recovery code.');
        return;
      }
      if (authMode === 'reset') {
        if (authForm.password !== confirmAuthPassword) {
          setAuthError('New passwords do not match.');
          return;
        }
        await confirmCustomerPasswordReset({ email, code: recoveryCode.trim(), password: authForm.password });
        setAuthMode('login');
        setAuthForm((current) => ({ ...current, password: '' }));
        setRecoveryCode('');
        setConfirmAuthPassword('');
        setAuthNotice('Password changed. Sign in with your new customer password.');
        return;
      }
      const result = authMode === 'signup'
        ? await signupStorefrontCustomer({ name: authForm.name.trim(), email, password: authForm.password })
        : await loginStorefrontCustomer({ email, password: authForm.password });
      // Isolate all state from a previous customer before opening this account.
      const previousGuestToken = guestSession?.access_token;
      clearPrivate();
      if (previousGuestToken) void endStorefrontSession(previousGuestToken).catch(() => {});
      setCustomer(result);
      setCustomerVerified(true);
      try { sessionStorage.setItem(ACCOUNT_KEY, JSON.stringify(result)); } catch { /* Optional. */ }
      setNotice(`Signed in as ${result.customer_name}. Your account messages will appear below; visitor messages do not transfer.`);
    } catch (cause) {
      setAuthError(authMode === 'login' && cause.status === 401
        ? 'Check your customer email and password, or use Forgot password. Owner and customer accounts sign in separately.'
        : cause.message);
    } finally { setAuthBusy(false); }
  }

  async function signOutCustomer() {
    if (!customer || busy || authBusy || requestInFlight.current) return;
    const token = customer.access_token;
    clearPrivate();
    const epoch = authEpoch.current;
    setNotice('Signed out. Sign in again to view your saved messages.');
    setError('');
    try { await logoutStorefrontCustomer(token); }
    catch { if (epoch === authEpoch.current) setAuthError('Signed out on this tab, but the server could not end this session.'); }
  }

  async function endVisitorSession() {
    if (!guestSession || busy || authBusy || requestInFlight.current) return;
    const token = guestSession.access_token;
    clearPrivate();
    setError('');
    setNotice('Visitor session ended. Its message history cannot be recovered. You can start a new private request.');
    try { await endStorefrontSession(token); }
    catch { setError('This tab was cleared, but the server could not confirm the visitor session ended. It will expire automatically.'); }
  }

  async function perform(action) {
    if (requestInFlight.current) return;
    requestInFlight.current = true;
    const epoch = authEpoch.current;
    setBusy(true);
    setError('');
    setNotice('');
    try { await action(); }
    catch (cause) {
      if (epoch !== authEpoch.current) return;
      if (cause.status === 401) {
        if (customer?.access_token) {
          clearPrivate();
          setAuthError('Your customer session ended. Sign in again to see your history.');
        } else {
          clearPrivate();
          setError('Your private visitor session expired. Start again to send a new request.');
        }
      } else setError(cause.message);
    } finally { requestInFlight.current = false; setBusy(false); }
  }

  async function refreshPrivateConversation() {
    if (loadingThread || requestInFlight.current) return;
    const session = customerVerified ? customer : guestVerified ? guestSession : null;
    if (!session?.access_token) return;
    const epoch = authEpoch.current;
    setLoadingThread(true);
    try {
      const result = await getStorefrontConversation(session.access_token);
      if (epoch !== authEpoch.current) return;
      setConversation(result.conversation || null);
      setError('');
    } catch (cause) {
      if (epoch !== authEpoch.current) return;
      if (cause.status === 401) {
        clearPrivate();
        if (customer) setAuthError('Your customer session ended. Sign in again to see your replies.');
        else setError('Your visitor session expired. Its order updates require the original session.');
      } else setError(cause.message);
    } finally {
      if (epoch === authEpoch.current) setLoadingThread(false);
    }
  }

  function addItem(product) {
    if (customer && !customerVerified) return;
    const available = Math.min(10, Number(product.stock_qty || 0));
    if (available < 1) return;
    if (!cart[product.id] && Object.keys(cart).length >= 5) {
      setError('Select up to five different products per request.');
      return;
    }
    setError('');
    setCart((current) => ({
      ...current, [product.id]: Math.min(available, (current[product.id] || 0) + 1),
    }));
  }

  function addSelectedProduct() {
    if (customer && !customerVerified) return;
    const product = catalogue?.products?.find((row) => row.id === selectedProductId);
    if (!product || Number(product.stock_qty) < 1) return;
    if (!cart[product.id] && Object.keys(cart).length >= 5) {
      setError('Select up to five different products per request.');
      return;
    }
    const maximum = Math.min(10, Number(product.stock_qty));
    const quantity = Number(selectedQuantity);
    if (!Number.isSafeInteger(quantity) || quantity < 1 || quantity > maximum) return;
    setError('');
    setCart((current) => ({
      ...current, [product.id]: Math.min(maximum, (current[product.id] || 0) + quantity),
    }));
    setSelectedProductId('');
    setSelectedQuantity('1');
  }

  function changeQuantity(product, quantity) {
    const maximum = Math.min(10, Number(product.stock_qty || 0));
    const next = Number(quantity);
    if (!Number.isSafeInteger(next) || next < 1 || next > maximum) return;
    setCart((current) => ({ ...current, [product.id]: next }));
  }

  function removeItem(productId) {
    setCart((current) => {
      const copy = { ...current };
      delete copy[productId];
      return copy;
    });
  }

  function askProduct(product) {
    if (customer && !customerVerified) { setAuthError('Your account is being checked. Retry the account check or sign out.'); return; }
    if (!customer) { promptSignIn('ask the ShopSync AI assistant'); return; }
    setMessage(`Could you tell me more about ${product.name} (${product.sku})?`);
    pendingMessageId.current = '';
    openShopSection('storefront-conversation');
    window.setTimeout(() => messageInput.current?.focus(), 100);
  }

  function submitMessage(event, kind) {
    event.preventDefault();
    if (!customer || !customerVerified) { promptSignIn('ask a question or report a complaint'); return; }
    const text = (kind === 'complaint' ? complaintMessage : message).trim();
    if (!text || text.length > 500 || requestInFlight.current) return;
    const pendingId = kind === 'complaint' ? pendingComplaintId : pendingMessageId;
    if (!pendingId.current) pendingId.current = makeId();
    const externalId = pendingId.current;
    const epoch = authEpoch.current;
    perform(async () => {
      const result = await sendStorefrontAssistantMessage(customer.access_token, {
        text, external_id: externalId, kind,
      });
      if (epoch !== authEpoch.current) return;
      setConversation(result.conversation || null);
      pendingId.current = '';
      if (kind === 'complaint') setComplaintMessage('');
      else setMessage('');
      setNotice(result.needs_owner_review
        ? 'This needs a person to review it. Your exact message is in the owner inbox; an owner reply will appear here.'
        : 'ShopSync AI responded in your private conversation below.');
    });
  }

  const products = catalogue?.products || [];
  const chosenProduct = products.find((product) => product.id === selectedProductId);
  const selected = products.filter((product) => Number(cart[product.id]) > 0);
  const missingCartProducts = Object.keys(cart).filter((id) => Number(cart[id]) > 0
    && !products.some((product) => product.id === id));
  const total = selected.reduce((sum, product) => sum + Number(product.price_cents || 0) * cart[product.id], 0);
  const stockChanged = selected.some((product) => Number(product.stock_qty) < Number(cart[product.id]));
  const activeIdentity = customerVerified ? customer?.customer_id : guestVerified ? guestSession?.customer_id : null;
  const selectedCountry = COUNTRY_OPTIONS.find((country) => country.country === phoneCountry);
  const countryResults = searchCountryCodes(countrySearch);
  const whatsappChatNumber = catalogue?.whatsapp_chat?.available
    && typeof catalogue.whatsapp_chat.phone_number === 'string'
    && /^[1-9][0-9]{7,14}$/.test(catalogue.whatsapp_chat.phone_number)
    ? catalogue.whatsapp_chat.phone_number : null;

  function sendOrderAttempt(attempt, requestBody = null, confirmationMode = 'whatsapp') {
    if (requestInFlight.current || (customer && !customerVerified)) return;
    // The saved body and external_id must travel together on every retry.
    // Never rebuild the retry from a potentially edited or reloaded form.
    const epoch = authEpoch.current;
    perform(async () => {
      const visitor = await ensureVisitor();
      if (epoch !== authEpoch.current) return;
      const exactAttempt = attempt || {
        customer_id: visitor.customer_id,
        mode: confirmationMode,
        body: { ...requestBody, external_id: makeId() },
      };
      if (exactAttempt.customer_id !== visitor.customer_id) {
        throw new Error('This saved request belongs to another session. Sign in with the original account or discard it.');
      }
      if (!attempt) rememberPendingOrder(exactAttempt);
      // Previously saved requests keep their original route on retry. A browser
      // draft is always confirmed by a separate, deliberate customer click.
      const browserCheckout = exactAttempt.mode === 'browser';
      const result = browserCheckout
        ? await createStorefrontCheckoutDraft(visitor.access_token, {
          items: exactAttempt.body.items,
          contact_phone: exactAttempt.body.contact_phone,
          delivery_address: exactAttempt.body.delivery_address,
          payment_preference: exactAttempt.body.payment_preference,
          external_id: exactAttempt.body.external_id,
          ...(exactAttempt.body.note ? { note: exactAttempt.body.note } : {}),
        })
        : await requestStorefrontOrder(visitor.access_token, exactAttempt.body);
      if (epoch !== authEpoch.current) return;
      if (result.conversation) setConversation(result.conversation);
      forgetPendingOrder();
      if (result.checkout_mode === 'contact_request') {
        // The WhatsApp route could not place an order for this number. Preserve
        // or restore the cart so a reloaded customer can choose browser checkout.
        setCart(Object.fromEntries(exactAttempt.body.items.map((item) => [item.product_id, item.quantity])));
        const originalPhone = exactAttempt.body.contact_phone || '';
        const matchingCountry = COUNTRY_OPTIONS.filter(({ callingCode }) => originalPhone.startsWith(`+${callingCode}`))
          .sort((a, b) => b.callingCode.length - a.callingCode.length)[0];
        if (matchingCountry) setPhoneCountry(matchingCountry.country);
        setContactPhone(originalPhone);
        setDeliveryAddress(exactAttempt.body.delivery_address || '');
        setPaymentPreference(exactAttempt.body.payment_preference || 'cash_on_delivery');
        setNote(exactAttempt.body.note || '');
        setWhatsappOptIn(false);
        setNotice('WhatsApp confirmation is unavailable for this number. Your contact inquiry was saved, but no order was placed. Review the cart and choose browser checkout below.');
        openShopSection('storefront-cart');
        return;
      }
      if (browserCheckout && result.order) {
        setOrders((current) => [result.order, ...current.filter((row) => row.id !== result.order.id)]);
      }
      setCart({});
      setSelectedProductId('');
      setSelectedQuantity('1');
      setContactPhone('');
      setDeliveryAddress('');
      setPaymentPreference('cash_on_delivery');
      setNote('');
      setWhatsappOptIn(false);
      void refreshOrderHistory(visitor.access_token, epoch).catch(() => {});
      setNotice(browserCheckout
        ? `Draft ${result.order?.id || ''} prepared. Review the saved summary in Your private orders and press Confirm order. Only a fraud score above the threshold requires owner approval.`
        : 'WhatsApp confirmation was requested. Check Your private orders for its delivery status; reply YES only after receiving and checking the latest message. Only a fraud score above the threshold requires owner approval.');
      openShopSection(browserCheckout ? 'storefront-orders' : 'storefront-conversation');
    });
  }

  function submitOrderRequest(event) {
    event.preventDefault();
    if (customer && !customerVerified) return;
    if (!selected.length || stockChanged || missingCartProducts.length || requestInFlight.current) return;
    setError('');
    const address = deliveryAddress.trim().replace(/\s+/g, ' ');
    if (address.length < 5 || address.length > 240) {
      setFieldErrors({ phone: '', address: address.length < 5
        ? 'Enter a delivery address with at least five characters (street, area and city).'
        : 'Delivery address must be 240 characters or fewer.' });
      addressInput.current?.focus();
      return;
    }
    if (editingOrderId) {
      const original = orders.find((order) => order.id === editingOrderId);
      if (!original?.can_edit_draft) {
        setError('This draft can no longer be changed. Refresh orders to see its current status.');
        return;
      }
      if (!whatsappOptIn) {
        setError('Agree to receive a new WhatsApp confirmation message before replacing this draft.');
        return;
      }
      setFieldErrors({ phone: '', address: '' });
      replaceDraft(original, {
        items: selected.map((product) => ({ product_id: product.id, quantity: cart[product.id] })),
        delivery_address: address,
        payment_preference: paymentPreference,
        whatsapp_confirmation_opt_in: true,
        ...(note.trim() ? { note: note.trim() } : {}),
      });
      return;
    }
    let phone;
    try { phone = internationalContactPhone(phoneCountry, contactPhone); }
    catch (cause) {
      setFieldErrors({ phone: cause.message, address: '' });
      phoneInput.current?.focus();
      return;
    }
    setFieldErrors({ phone: '', address: '' });
    const request = {
      items: selected.map((product) => ({ product_id: product.id, quantity: cart[product.id] })),
      contact_phone: phone,
      delivery_address: address,
      payment_preference: paymentPreference,
      whatsapp_confirmation_opt_in: whatsappOptIn,
      ...(note.trim() ? { note: note.trim() } : {}),
    };
    const previous = pendingOrderRequest.current;
    const currentId = customer?.customer_id || guestSession?.customer_id;
    if (previous && previous.customer_id !== currentId) {
      setError('This saved request belongs to another visitor session. Discard it before starting a new request.');
      return;
    }
    if (previous) {
      if (JSON.stringify({ ...request, external_id: previous.body.external_id })
          !== JSON.stringify(previous.body)) {
        setError('Your saved request may already have reached the owner. Retry that request, or discard it before submitting changed details as a new request.');
        return;
      }
      sendOrderAttempt(previous);
      return;
    }
    sendOrderAttempt(null, request, whatsappOptIn && catalogue?.whatsapp_confirmation_available ? 'whatsapp' : 'browser');
  }

  return <div className="app-shell storefront-shell">
    <a className="skip-link" href="#shop-content">Skip to main content</a>
    <header className="site-header storefront-header">
      <Brand />
      <nav className="storefront-nav" aria-label="Shop navigation" onClick={event => {const link=event.target.closest('a');const section=link?.getAttribute('href')?.slice(1);if(SHOP_SECTIONS.includes(section)){event.preventDefault();openShopSection(section);}}}>
        <a href="#storefront-products" aria-current={shopSection === 'storefront-products' ? 'page' : undefined}>Products</a>
        <a href="#customer-account" aria-current={shopSection === 'customer-account' ? 'page' : undefined}>{customer ? 'Your account' : 'Sign in'}</a>
        <a href="#storefront-cart" aria-current={shopSection === 'storefront-cart' ? 'page' : undefined}>Your cart{selected.length ? ` (${selected.length})` : ''}</a>
        <a href="#storefront-orders" aria-current={shopSection === 'storefront-orders' ? 'page' : undefined}>Your orders</a>
        <a href="#storefront-conversation" aria-current={shopSection === 'storefront-conversation' ? 'page' : undefined}>Messages</a>
        <a href="/welcome">About ShopSync</a>
      </nav>
    </header>

    <main id="shop-content" className="storefront-main" data-section={shopSection}>
      <div className="shop-context"><span>Customer shop <span aria-hidden="true">/</span> <strong>{SHOP_SECTION_NAMES[shopSection]}</strong></span>{shopSection !== 'storefront-products' && <button type="button" onClick={() => openShopSection('storefront-products')}>Continue shopping →</button>}</div>
      <section className="storefront-hero" aria-labelledby="storefront-heading">
        <div>
          <div className="eyebrow">CUSTOMER SHOP</div>
          <span className="shop-brand-label">{catalogue?.brand_name || 'ShopSync AI'}</span><h1 id="storefront-heading">Good finds.<br />A simpler way to shop.</h1>
          <p>Browse products and build a cart without signing in. Sign in for private, multilingual help from ShopSync AI.</p>
          {whatsappChatNumber && <div className="storefront-hero__whatsapp">
            <a href={`https://wa.me/${whatsappChatNumber}`} target="_blank" rel="noopener noreferrer" aria-label={`Chat on WhatsApp with ${catalogue?.brand_name || 'ShopSync AI'} at +${whatsappChatNumber} (opens a new tab)`}>Chat on WhatsApp ↗</a>
            <small>Ask about products on WhatsApp. Opening this chat does not place or confirm an order.</small>
          </div>}
          {!whatsappChatNumber && <div className="storefront-hero__whatsapp">
            <button className="button button--secondary" type="button" disabled>Chat on WhatsApp</button>
            <small>WhatsApp chat is unavailable until the shop connects its business number. You can use ShopSync AI below.</small>
          </div>}
        </div>
        <div className="storefront-hero__aside"><span className="eyebrow">A LITTLE HELP, WHEN YOU NEED IT</span><h2>Find your next<br />favourite.</h2><p>Ask about a product, check availability, or get help from the shop.</p><a className="button button--primary" href="#storefront-conversation" onClick={event => {event.preventDefault();openShopSection('storefront-conversation');}}>Ask ShopSync AI →</a><small>Order confirmation and payment status are shown separately at checkout.</small></div>
      </section>

      {catalogueError && <div className="feature-error" role="alert">The shop is unavailable right now. {catalogueError} <button type="button" className="button button--quiet" onClick={refreshProducts}>Retry</button></div>}
      {error && <div className="feature-error" role="alert">{error}</div>}
      {notice && <div className="feature-success" role="status">{notice}</div>}


      <section id="storefront-products" className="storefront-section" aria-labelledby="storefront-products-title">
        <div className="storefront-section__header"><div><div className="eyebrow">CATALOGUE</div><h2 id="storefront-products-title">Products</h2></div><button type="button" className="button button--quiet" onClick={refreshProducts}>Refresh products</button></div>
        {!catalogue && !catalogueError && <p className="feature-note" role="status">Loading products…</p>}
        {catalogue && products.length === 0 && <p className="feature-note">The owner has not listed any products yet. Sign in to ask ShopSync AI for help below.</p>}
        <div className="storefront-products">
          {products.map((product) => {
            const picture = productMediaUrl(product.image_url);
            const video = productMediaUrl(product.video_url);
            return <article className="storefront-product" id={`storefront-product-${product.id}`} key={product.id}>
              <div className="storefront-product__visual">{picture
                ? <button type="button" className="storefront-product__image-button" aria-label={`Open full picture of ${product.name}`} onClick={() => setSelectedImage({ src: picture, name: product.name })}><img src={picture} alt="" loading="lazy" /><span className="storefront-product__zoom">View picture</span></button>
                : <span aria-hidden="true">{(product.name || 'P').slice(0, 1).toUpperCase()}</span>}</div>
              <div className="storefront-product__details"><span className="storefront-product__sku">{product.sku}</span><h3>{product.name}</h3><strong>{money(product.price_cents)}</strong><span className={Number(product.stock_qty) > 0 ? 'storefront-product__stock' : 'storefront-product__stock storefront-product__stock--empty'}>{Number(product.stock_qty) > 0 ? `${product.stock_qty} available` : 'Out of stock'}</span></div>
              {video && <video className="storefront-product__video" src={video} poster={picture || undefined} controls preload="none" aria-label={`${product.name} product video`} />}
              <div className="storefront-product__actions"><button type="button" className="button button--secondary" onClick={() => askProduct(product)}>Ask ShopSync AI</button><button type="button" className="button button--primary" disabled={busy || (customer && !customerVerified) || Number(product.stock_qty) < 1 || Number(cart[product.id]) >= Math.min(10, Number(product.stock_qty))} onClick={() => addItem(product)}>{Number(product.stock_qty) < 1 ? 'Out of stock' : 'Add to cart'}</button></div>
              <ProductReviews key={`${product.id}:${customerVerified ? customer?.customer_id : 'guest'}`}
                product={product} customerToken={customerVerified ? customer?.access_token : null}
                refreshRevision={reviewRefreshRevision}
                onSignIn={() => promptSignIn('leave a public product review')}
                onReviewSaved={refreshProducts} />
            </article>;
          })}
        </div>
      </section>

      <section id="customer-account" className="storefront-account" aria-labelledby="customer-account-title">
        {customer && customerVerified ? <>
          <div><div className="eyebrow">YOUR PRIVATE ACCOUNT</div><h2 id="customer-account-title">Welcome back, {customer.customer_name}</h2><p>{customer.email} · Your messages and requests belong only to this account.</p></div>
          <button type="button" className="button button--quiet" onClick={signOutCustomer} disabled={busy || authBusy}>Sign out</button>
        </> : customer ? <div role="status"><h2 id="customer-account-title">Checking your customer account…</h2><p>Your saved session is being verified before showing personal details.</p>{authError && <div className="feature-error" role="alert">{authError} <button type="button" className="button button--quiet" onClick={() => { setAuthError(''); setAccountRetryRevision((revision) => revision + 1); }}>Retry account check</button> <button type="button" className="button button--quiet" onClick={signOutCustomer}>Sign out</button></div>}</div> : <>
          <div><div className="eyebrow">OPTIONAL CUSTOMER ACCOUNT</div><h2 id="customer-account-title">{authMode === 'signup' ? 'Create your customer account' : authMode === 'forgot' ? 'Recover your customer account' : authMode === 'reset' ? 'Choose a new customer password' : 'Sign in to your customer account'}</h2><p>You can send an order request with a contact number and address without signing up. Sign in to ask ShopSync AI a private question, report a complaint, recover account history, and write product reviews. Visitor messages stay private to this browser tab, expire, and do not transfer into an account.</p>{guestSession && <button type="button" className="button button--quiet storefront-end-visit" onClick={endVisitorSession} disabled={busy || authBusy}>End visitor session</button>}</div>
          <div className="storefront-account__entry">
            <div className="storefront-account__tabs" role="group" aria-label="Customer account options">
              <button type="button" className={`button ${authMode === 'login' ? 'button--primary' : 'button--quiet'}`} aria-pressed={authMode === 'login'} onClick={() => chooseAccountMode('login')} disabled={authBusy || busy}>Sign in</button>
              <button type="button" className={`button ${authMode === 'signup' ? 'button--primary' : 'button--quiet'}`} aria-pressed={authMode === 'signup'} onClick={() => chooseAccountMode('signup')} disabled={authBusy || busy}>Create account</button>
            </div>
            <form className="storefront-account__form" onSubmit={submitAccount}>
              {authMode === 'signup' && <label>Full name<input type="text" autoComplete="name" required minLength="2" maxLength="80" disabled={authBusy || busy} value={authForm.name} onChange={(event) => setAuthForm((current) => ({ ...current, name: event.target.value }))} /></label>}
              <label>Email<input ref={emailInput} type="email" autoComplete="section-customer username" readOnly={authMode === 'reset'} required maxLength="254" disabled={authBusy || busy} value={authForm.email} onChange={(event) => setAuthForm((current) => ({ ...current, email: event.target.value }))} /></label>
              {authMode === 'reset' && <label>Recovery code<input type="text" autoComplete="one-time-code" required minLength="32" maxLength="128" disabled={authBusy || busy} value={recoveryCode} onChange={(event) => setRecoveryCode(event.target.value)} /></label>}
              {authMode !== 'forgot' && <label>{authMode === 'reset' ? 'New password' : 'Password'}<input type="password" autoComplete={authMode === 'login' ? 'section-customer current-password' : 'section-customer new-password'} required minLength={authMode === 'login' ? undefined : 12} disabled={authBusy || busy} value={authForm.password} onChange={(event) => setAuthForm((current) => ({ ...current, password: event.target.value }))} /></label>}
              {authMode === 'reset' && <label>Confirm new password<input type="password" autoComplete="section-customer new-password" required minLength="12" disabled={authBusy || busy} value={confirmAuthPassword} onChange={(event) => setConfirmAuthPassword(event.target.value)} /></label>}
              {authMode === 'login' && <button type="button" className="auth-link" onClick={() => chooseAccountMode('forgot')} disabled={authBusy || busy}>Forgot password?</button>}
              {authMode === 'reset' && <button type="button" className="auth-link" onClick={() => chooseAccountMode('forgot')} disabled={authBusy || busy}>Request a new code</button>}
              <button type="submit" className="button button--primary" disabled={authBusy || busy}>{authBusy ? 'Please wait?' : authMode === 'signup' ? 'Create account' : authMode === 'forgot' ? 'Email reset code' : authMode === 'reset' ? 'Reset password' : 'Sign in'}</button>
              <small>On a shared device, sign out when finished. Sign in again next time to recover your messages.</small>
            </form>
            {authNotice && <div className="feature-note" role="status">{authNotice}</div>}
            {authError && <div className="feature-error" role="alert">{authError}</div>}
          </div>
        </>}
      </section>

      <section id="storefront-orders" className="storefront-section storefront-order-history" aria-labelledby="storefront-orders-title">
        <div className="storefront-section__header">
          <div><div className="eyebrow">YOUR PRIVATE ORDERS</div><h2 id="storefront-orders-title">Track and manage your orders</h2></div>
          {activeIdentity && <button type="button" className="button button--quiet" disabled={ordersLoading || busy} onClick={() => {
            const session = customerVerified ? customer : guestVerified ? guestSession : null;
            if (!session) return;
            const epoch = authEpoch.current;
            setOrdersLoading(true);
            refreshOrderHistory(session.access_token, epoch).catch((cause) => {
              if (epoch === authEpoch.current) setOrdersError(cause.message);
            }).finally(() => {
              if (epoch === authEpoch.current) setOrdersLoading(false);
            });
          }}>Refresh orders</button>}
        </div>
        <p className="storefront-muted">Only orders linked to this signed-in account or original visitor session appear here. Browser checkout creates a draft that you confirm below; a contact inquiry alone is not an order.</p>
        {activeIdentity && replacementAttempt?.customer_id === activeIdentity && <div className="feature-note storefront-replacement-retry" role="status">
          <p>A change to draft {replacementAttempt.order_id} may have reached the server. Retry the exact saved replacement before submitting different details; the first draft may already be cancelled.</p>
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => performSavedReplacement(replacementAttempt)}>{busy ? 'Checking…' : 'Retry saved replacement'}</button>{' '}
          {replacementRejected && orders.find((order) => order.id === replacementAttempt.order_id)?.can_start_new_edit && <button type="button" className="button button--quiet" disabled={busy} onClick={() => {
            forgetDraftReplacement();
            setNotice('The server confirms the original draft was not replaced. You can change it and try again.');
          }}>Start different edit</button>}
        </div>}
        {!activeIdentity && <p className="feature-note">Sign in to view saved orders, or use the same private visitor session you used to request an order. Your phone number alone cannot unlock order history.</p>}
        {activeIdentity && ordersError && <div className="feature-error" role="alert">Could not load your orders: {ordersError}</div>}
        {activeIdentity && ordersLoading && !orders.length && <p className="feature-note" role="status">Loading your orders…</p>}
        {activeIdentity && !ordersLoading && !ordersError && !orders.length && <p className="feature-note">No placed or awaiting-confirmation orders for this session yet.</p>}
        {activeIdentity && orders.length > 0 && <div className="storefront-orders">
          {orders.map((order) => <article className="storefront-order" key={order.id}>
            <div className="storefront-order__heading"><div><strong>Order {order.id}</strong><small>{timeOf(order.created_at)}</small></div><span className={`storefront-order__status ${order.status === 'DRAFT' || order.status === 'RISK_HOLD' ? 'storefront-order__status--pending' : ''}`}>{orderStatusLabel(order.status)}</span></div>
            <ul className="storefront-order__items">{(order.items || []).map((item, index) => <li key={`${item.product_id || item.sku}-${index}`}>{item.quantity} × {item.name || item.sku} at {money(item.unit_price_cents)} each <span>{money(Number(item.unit_price_cents || 0) * Number(item.quantity || 0))}</span></li>)}</ul>
            <dl className="storefront-order__details"><div><dt>Total</dt><dd>{money(order.total_cents)}</dd></div><div><dt>Payment</dt><dd>{paymentLabel(order.payment_method)}</dd></div><div><dt>Payment status</dt><dd>{String(order.payment_status || 'UNPAID').replaceAll('_', ' ').toLowerCase()}</dd></div><div><dt>Delivery</dt><dd>{order.delivery_address}</dd></div></dl>
            {order.status === 'DRAFT' && <p className="storefront-order__hint">{draftConfirmationMessage(order)}</p>}
            {order.status === 'RISK_HOLD' && <p className="storefront-order__hint">Waiting for owner approval. Your order is not confirmed yet.</p>}
            {order.return_request && <p className="storefront-order__hint">{order.return_request.kind === 'RETURN' ? 'Return' : 'Refund'} request: {String(order.return_request.status || '').replaceAll('_', ' ').toLowerCase()}.{order.return_request.reason ? ` Your reason: ${order.return_request.reason}.` : ''}{order.return_request.owner_reason ? ` Owner reason: ${order.return_request.owner_reason}` : ''}</p>}
            <div className="storefront-order__actions">
              {order.can_edit_draft && order.confirmation_channel !== 'browser' && <button type="button" className="button button--secondary" disabled={busy || !!pendingOrder || !!replacementAttempt} onClick={() => startDraftEdit(order)}>Replace draft</button>}
              {order.status === 'DRAFT' && order.can_confirm_browser && <button type="button" className="button button--primary" disabled={busy} onClick={() => performOrderAction(order.id, 'confirm-browser')}>Confirm this order</button>}
              {order.status === 'DRAFT' && order.can_discard_draft && <button type="button" className="button button--quiet" disabled={busy} onClick={() => { setReturnDraft(null); setOrderDecision({ id: order.id, verb: 'discard' }); }}>Discard draft</button>}
              {order.status !== 'DRAFT' && order.can_cancel && <button type="button" className="button button--quiet" disabled={busy} onClick={() => { setReturnDraft(null); setOrderDecision({ id: order.id, verb: 'cancel' }); }}>Cancel unshipped order</button>}
              {order.can_request_return && !order.return_request && <><button type="button" className="button button--secondary" disabled={busy} onClick={() => { setOrderDecision(null); setReturnDraft({ id: order.id, kind: 'RETURN', reason: '' }); }}>Request return</button><button type="button" className="button button--secondary" disabled={busy} onClick={() => { setOrderDecision(null); setReturnDraft({ id: order.id, kind: 'REFUND', reason: '' }); }}>Request refund</button></>}
            </div>
            {orderDecision?.id === order.id && <div className="storefront-order__confirm" role="group" aria-label={`Confirm ${orderDecision.verb} for order ${order.id}`}>
              <p>{orderDecision.verb === 'discard' ? 'Discard this draft? It can no longer be confirmed.' : 'Cancel this unshipped order? Confirmed stock and sale records will be reversed.'}</p>
              <button type="button" className="button button--primary" disabled={busy} onClick={() => performOrderAction(order.id, orderDecision.verb)}>{busy ? 'Saving…' : 'Confirm'}</button>{' '}
              <button type="button" className="button button--quiet" disabled={busy} onClick={() => setOrderDecision(null)}>Keep order</button>
            </div>}
            {returnDraft?.id === order.id && <form className="storefront-order__return" onSubmit={(event) => { event.preventDefault(); if (returnDraft.reason.trim().length >= 3) performOrderAction(order.id, returnDraft.kind, returnDraft.reason.trim()); }}>
              <label htmlFor={`storefront-order-reason-${order.id}`}>Reason for {returnDraft.kind === 'RETURN' ? 'return' : 'refund'}</label>
              <textarea id={`storefront-order-reason-${order.id}`} rows={2} minLength={3} maxLength={500} required value={returnDraft.reason} onChange={(event) => setReturnDraft({ ...returnDraft, reason: event.target.value })} disabled={busy} placeholder="What happened with this order?" />
              <small>Your request needs owner approval. For a return, stock is restored only after the item has been received and accepted. Provider refunds may require manual processing.</small>
              <div><button type="submit" className="button button--primary" disabled={busy || returnDraft.reason.trim().length < 3}>{busy ? 'Saving…' : 'Send request'}</button>{' '}<button type="button" className="button button--quiet" disabled={busy} onClick={() => setReturnDraft(null)}>Keep order</button></div>
            </form>}
          </article>)}
        </div>}
      </section>

      <div className="storefront-bottom">
        <section id="storefront-cart" className="storefront-section storefront-cart" aria-labelledby="storefront-cart-title">
          <div className="eyebrow">YOUR CART</div><h2 id="storefront-cart-title">{editingOrderId ? `Replace draft ${editingOrderId}` : 'Place an order'}</h2>
          <p className="storefront-muted">{editingOrderId ? 'Changing this draft creates a new order reference and asks for your permission to send a new WhatsApp confirmation. The previous YES/NO becomes invalid. Your original contact number remains linked to this order.' : 'Choose products, phone number and delivery address. Prepare a browser draft and then confirm its saved summary here, or opt in to WhatsApp and reply YES when available. Fraud scores above the threshold need owner approval.'}</p>
          {editingOrderId && <button type="button" className="button button--quiet storefront-edit-abort" onClick={stopDraftEdit} disabled={busy}>Stop editing</button>}
          {activeIdentity && pendingOrder?.customer_id === activeIdentity && <div className="feature-note" role="status">
            <p>Your order details may already be saved. Retry the exact saved request safely, even after reloading. Forgetting this browser copy does not cancel a server draft; use Your orders above to discard an actual draft.</p>
            <button type="button" className="button button--secondary" disabled={busy}
              onClick={() => sendOrderAttempt(pendingOrder)}>{busy ? 'Checking…' : 'Retry saved request'}</button>{' '}
            <button type="button" className="button button--quiet" disabled={busy}
              onClick={forgetPendingOrder}>Forget retry copy</button>
          </div>}
          <form className="storefront-request-form" onSubmit={submitOrderRequest} noValidate>
            {customerVerified && <p className="storefront-muted">Requesting as {customer.customer_name}</p>}
            {!editingOrderId && <fieldset className="storefront-phone" disabled={busy || (customer && !customerVerified)}>
              <legend>Contact phone</legend>
              <div className="storefront-phone__row">
                <div className="storefront-phone__country">
                  <button type="button" className="storefront-phone__toggle" aria-expanded={countryMenuOpen} aria-controls="storefront-country-list" onClick={() => setCountryMenuOpen((open) => !open)}>{selectedCountry?.name || phoneCountry} (+{selectedCountry?.callingCode}) ▾</button>
                  {countryMenuOpen && <div className="storefront-phone__menu">
                    <label htmlFor="storefront-country-search">Search country or calling code</label>
                    <input id="storefront-country-search" type="search" autoComplete="off" value={countrySearch} onChange={(event) => setCountrySearch(event.target.value)} onKeyDown={(event) => {
                      if (event.key === 'Escape') { setCountryMenuOpen(false); event.currentTarget.closest('.storefront-phone__country')?.querySelector('.storefront-phone__toggle')?.focus(); }
                      if (event.key === 'ArrowDown') { event.preventDefault(); document.querySelector('#storefront-country-list button')?.focus(); }
                      if (event.key === 'Enter') { event.preventDefault(); if (countryResults.length) { setPhoneCountry(countryResults[0].country); setFieldErrors((current) => ({ ...current, phone: '' })); setCountryMenuOpen(false); setCountrySearch(''); } }
                    }} placeholder="Search 245 countries and territories" />
                    <div id="storefront-country-list" className="storefront-phone__list" aria-label="Countries and calling codes">
                      {countryResults.map((option) => <button type="button" key={option.country} aria-current={option.country === phoneCountry ? 'true' : undefined} onClick={() => { setPhoneCountry(option.country); setFieldErrors((current) => ({ ...current, phone: '' })); setCountryMenuOpen(false); setCountrySearch(''); }} onKeyDown={(event) => { if (event.key === 'Escape') { setCountryMenuOpen(false); event.currentTarget.closest('.storefront-phone__country')?.querySelector('.storefront-phone__toggle')?.focus(); } }}><span>{option.name} ({option.country})</span><strong>+{option.callingCode}</strong></button>)}
                      {!countryResults.length && <p>No matching country code.</p>}
                    </div>
                  </div>}
                </div>
                <label className="storefront-field">Phone number
                  <input ref={phoneInput} type="tel" autoComplete="tel-national" inputMode="tel" value={contactPhone} onFocus={() => setCountryMenuOpen(true)} onChange={(event) => { setContactPhone(event.target.value); setFieldErrors((current) => ({ ...current, phone: '' })); }} aria-invalid={!!fieldErrors.phone} aria-describedby={fieldErrors.phone ? 'storefront-phone-error' : undefined} maxLength={25} required disabled={busy || (customer && !customerVerified)} placeholder={phoneCountry === 'PK' ? '0300 1234567' : phoneCountry === 'GB' ? '07123 456789' : 'National phone number'} />
                </label>
              </div>
              {fieldErrors.phone && <small id="storefront-phone-error" className="storefront-field-error" role="alert">{fieldErrors.phone}</small>}
              <small>Choose a country and enter the national number. We add its calling code automatically.</small>
            </fieldset>}
            <div className="storefront-product-picker">
              <label className="storefront-field">Product
                <select value={selectedProductId} onChange={(event) => { setSelectedProductId(event.target.value); setSelectedQuantity('1'); }} disabled={busy}>
                  <option value="">Select a product</option>
                  {products.map((product) => <option key={product.id} value={product.id} disabled={Number(product.stock_qty) < 1}>{product.name} · {money(product.price_cents)} · {product.stock_qty} available</option>)}
                </select>
              </label>
              <label className="storefront-field">Quantity
                <select value={selectedQuantity} onChange={(event) => setSelectedQuantity(event.target.value)} disabled={!chosenProduct || busy}>
                  {Array.from({ length: chosenProduct ? Math.min(10, Math.max(1, Number(chosenProduct.stock_qty) || 1)) : 1 }, (_, index) => <option key={index + 1} value={index + 1}>{index + 1}</option>)}
                </select>
              </label>
              <button type="button" className="button button--secondary" onClick={addSelectedProduct} disabled={!chosenProduct || Number(chosenProduct.stock_qty) < 1 || busy || (customer && !customerVerified)}>Add to cart</button>
            </div>
            {selected.length === 0 ? <p className="feature-note">Select a product above or add one here to prepare your request.</p>
              : <div className="storefront-cart__items">{selected.map((product) => <div className="storefront-cart__item" key={product.id}><div><strong>{product.name}</strong><small>{money(product.price_cents)} each</small></div><label>Quantity<select value={cart[product.id]} onChange={(event) => changeQuantity(product, event.target.value)} disabled={busy}>{Array.from({ length: Math.min(10, Number(product.stock_qty) || 0) }, (_, index) => <option key={index + 1} value={index + 1}>{index + 1}</option>)}</select></label><button type="button" className="button button--quiet" onClick={() => removeItem(product.id)} disabled={busy} aria-label={`Remove ${product.name}`}>Remove</button></div>)}</div>}
            <div className="storefront-cart__total"><span>Estimated product total</span><strong>{money(total)}</strong></div>
            <div className="storefront-request-fields">
              <label className="storefront-field">Payment preference
                <select value={paymentPreference} onChange={(event) => setPaymentPreference(event.target.value)} disabled={busy || (customer && !customerVerified)}>
                  <option value="cash_on_delivery">Cash on delivery</option>
                  <option value="bank_transfer">Bank transfer (owner will confirm)</option>
                </select>
              </label>
              <label className="storefront-field">Delivery address
                <input ref={addressInput} type="text" autoComplete="street-address" value={deliveryAddress} onChange={(event) => { setDeliveryAddress(event.target.value); setFieldErrors((current) => ({ ...current, address: '' })); }} aria-invalid={!!fieldErrors.address} aria-describedby={fieldErrors.address ? 'storefront-address-error' : undefined} minLength={5} maxLength={240} required disabled={busy || (customer && !customerVerified)} placeholder="Street, area and city" />
                {fieldErrors.address && <small id="storefront-address-error" className="storefront-field-error" role="alert">{fieldErrors.address}</small>}
              </label>
            </div>
            <label className="storefront-field">Note to owner (optional)<textarea value={note} maxLength={250} rows={3} onChange={(event) => setNote(event.target.value)} disabled={busy || (customer && !customerVerified)} placeholder="Any questions about sizing or availability?" /></label>
            {selected.length > 0 && <div className="storefront-order-preview" aria-label="Review order summary">
              <strong>Review before sending</strong>
              <p>{selected.map((product) => `${cart[product.id]} × ${product.name}`).join(', ')} · {money(total)}</p>
              <p>Payment: {paymentLabel(paymentPreference)}</p>
              <p>Delivery: {deliveryAddress.trim() || 'Enter your address above'}</p>
              {!editingOrderId && <p>Contact phone: {contactPhone.trim() || 'Enter your number above'}</p>}
            </div>}
            <small>Your contact details are used only for this order flow and do not authenticate you or expose another customer's history.</small>
            {stockChanged && <div className="feature-error" role="alert">Stock has changed. Reduce quantity or remove the unavailable item before sending.</div>}
            {missingCartProducts.length > 0 && <div className="feature-error" role="alert">A product in this draft is no longer listed. This order cannot be replaced as entered; discard it or contact the owner.</div>}
            {(editingOrderId || catalogue?.whatsapp_confirmation_available) && <label className="storefront-whatsapp-consent"><input type="checkbox" checked={whatsappOptIn} onChange={(event) => setWhatsappOptIn(event.target.checked)} disabled={busy || (customer && !customerVerified)} /> {editingOrderId ? 'I agree to receive a new WhatsApp confirmation for this replacement draft on my original order number.' : `I agree to receive an order confirmation message from ${catalogue?.brand_name || 'ShopSync AI'} on the WhatsApp number entered above. I can decline and use browser checkout instead.`}</label>}
            {!editingOrderId && !catalogue?.whatsapp_confirmation_available && <p className="storefront-muted">Automated WhatsApp order confirmation is currently unavailable. Prepare the browser draft below, then confirm it in Your private orders. {whatsappChatNumber && "The chat button above is for questions only; it does not confirm your order."}</p>}
            <button type="submit" className="button button--primary" disabled={busy || (customer && !customerVerified) || !selected.length || stockChanged || missingCartProducts.length > 0 || (editingOrderId && !whatsappOptIn)}>{busy ? 'Saving…' : editingOrderId ? 'Replace draft and send new confirmation' : whatsappOptIn && catalogue?.whatsapp_confirmation_available ? 'Send WhatsApp confirmation' : 'Prepare browser checkout'}</button>
            <small>Payment is only a preference. No charge or delivery booking occurs here. An order confirms only after your browser confirmation or verified WhatsApp YES, and high fraud risk still needs owner approval.</small>
          </form>
        </section>

        <section id="storefront-conversation" className="storefront-section storefront-conversation" aria-labelledby="storefront-conversation-title">
          <div className="eyebrow">CUSTOMER & COMMERCE AGENT</div>
          <div className="storefront-conversation__heading"><h2 id="storefront-conversation-title">Ask ShopSync AI</h2>
            {activeIdentity && <button type="button" className="button button--secondary" disabled={loadingThread || busy} onClick={refreshPrivateConversation}>Refresh replies</button>}
          </div>
          <p className="storefront-muted">Not sure what to buy? Tell the agent what you need and your budget in English, Urdu or Roman Urdu. It uses current products, prices and stock, and answers in your language. Questions and complaints require sign-in so only your account can read the reply. The owner handles cases that need a person.</p>
          {activeIdentity && conversation?.mode === 'human' && <p className="storefront-owner-review" role="status">A question, complaint or contact inquiry needs owner follow-up. Replies appear below and refresh automatically. Order approval status is shown separately under Your private orders.</p>}
          <div ref={threadBox} className="storefront-thread" aria-live="polite" aria-busy={loadingThread}>
            {customer && !customerVerified && <p className="storefront-thread__empty">Checking your account before showing its messages.</p>}
            {!customer && !guestVerified && <p className="storefront-thread__empty">Sign in to ask a private question or report a complaint. Guest order updates will appear here if you send an order.</p>}
            {activeIdentity && !conversation && <p className="storefront-thread__empty">{loadingThread ? 'Loading your private conversation…' : 'Your conversation is ready.'}</p>}
            {activeIdentity && conversation && (!conversation.messages || conversation.messages.length === 0) && <p className="storefront-thread__empty">No messages yet.</p>}
            {activeIdentity && (conversation?.messages || []).map((entry) => {
              const suggestions = entry.role === 'assistant'
                ? products.filter((product) => Number(product.stock_qty) > 0
                  && product.name?.length >= 3
                  && entry.text.toLocaleLowerCase().includes(product.name.toLocaleLowerCase())).slice(0, 5)
                : [];
              return <article className={`storefront-message storefront-message--${entry.role === 'customer' ? 'customer' : 'owner'}`} key={entry.id}>
                <strong>{entry.role === 'customer' ? 'You' : entry.role === 'owner' ? 'Owner' : entry.role === 'assistant' ? 'ShopSync AI' : 'System'}</strong>
                <p dir="auto">{entry.text}</p>
                {suggestions.length > 0 && <div className="storefront-suggestions" aria-label="Matching products">
                  {suggestions.map((product) => <a key={product.id} href={`#storefront-product-${product.id}`}>
                    {product.image_url && <img src={productMediaUrl(product.image_url)} alt="" loading="lazy" />}
                    <span>{product.name}<small>{money(product.price_cents)} · {product.stock_qty} available</small></span>
                  </a>)}
                </div>}
                <time dateTime={entry.created_at}>{timeOf(entry.created_at)}</time>
              </article>;
            })}
          </div>
          {customerVerified ? <div className="storefront-help-forms">
            <form className="storefront-message-form" onSubmit={(event) => submitMessage(event, 'query')}>
              <label htmlFor="storefront-message">Ask a product or budget question</label>
              <textarea ref={messageInput} id="storefront-message" rows={3} maxLength={500} required value={message} onChange={(event) => { setMessage(event.target.value); pendingMessageId.current = ''; }} disabled={busy} placeholder="For example: Mujhe 1500 rupees mein koi bag chahiye" />
              <button type="submit" className="button button--primary" disabled={busy || !message.trim()}>{busy ? 'Checking…' : 'Ask ShopSync AI'}</button>
            </form>
            <form className="storefront-message-form storefront-complaint-form" onSubmit={(event) => submitMessage(event, 'complaint')}>
              <label htmlFor="storefront-complaint">Report a complaint</label>
              <textarea id="storefront-complaint" rows={3} maxLength={500} required value={complaintMessage} onChange={(event) => { setComplaintMessage(event.target.value); pendingComplaintId.current = ''; }} disabled={busy} placeholder="Tell us what happened; include your own order ID if you have one." />
              <button type="submit" className="button button--secondary" disabled={busy || !complaintMessage.trim()}>{busy ? 'Checking…' : 'Report complaint'}</button>
            </form>
          </div> : <div className="feature-note">Questions and complaints are private to a signed-in account. <button className="button button--secondary" type="button" onClick={() => promptSignIn('ask ShopSync AI or report a complaint')}>Sign in to ask or complain</button></div>}
          <small className="storefront-conversation__hint">{customerVerified ? 'Only your signed-in account can retrieve its questions, complaints and replies. Sign out on shared devices.' : 'Guest orders use a temporary session in this tab; phone numbers alone cannot access anyone’s private messages.'} The owner can review your exact messages when needed.</small>
        </section>
      </div>
    </main>
    <footer className="product-footer"><Brand /><p>Products, people and orders. Connected.</p><nav aria-label="Footer"><a href="/welcome">About ShopSync</a><a href="/owner">Owner workspace</a><a href="/staff">Staff sign in</a></nav></footer>
    <dialog ref={previewDialog} className="storefront-photo-dialog" aria-label={selectedImage ? `${selectedImage.name} full picture` : 'Product picture'} onClose={() => setSelectedImage(null)} onClick={(event) => { if (event.target === event.currentTarget) previewDialog.current?.close(); }}>
      {selectedImage && <><button type="button" className="button button--quiet storefront-photo-dialog__close" onClick={() => previewDialog.current?.close()}>Close picture</button><img src={selectedImage.src} alt={`${selectedImage.name} full product picture`} /></>}
    </dialog>
  </div>;
}
