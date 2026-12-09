const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

async function request(path, token, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(typeof options.body === 'string' ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    });
  } catch {
    throw new Error('Cannot reach the backend. Check that the FastAPI server is running.');
  }

  const raw = await response.text();
  let data = {};
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      throw new Error('The backend returned a response that is not valid JSON.');
    }
  }

  if (!response.ok) {
    const detail = data.detail || data.error || `Request failed (${response.status}).`;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg || String(item)).join('; ')
      : typeof detail === 'string' ? detail : JSON.stringify(detail);
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

export function registerOwner({ name, email, businessName, password }) {
  return request('/api/account/signup', null, {
    method: 'POST',
    body: JSON.stringify({ name, email, business_name: businessName, password }),
  });
}

export function loginOwner({ email, password }) {
  return request('/api/account/login', null, {
    method: 'POST', body: JSON.stringify({ email, password }),
  });
}

export function requestPasswordReset({ email }) {
  return request('/api/account/password-reset/request', null, {
    method: 'POST', body: JSON.stringify({ email }),
  });
}

export function confirmPasswordReset({ email, code, password }) {
  return request('/api/account/password-reset/confirm', null, {
    method: 'POST', body: JSON.stringify({ email, code, password }),
  });
}

export function logoutOwner(token) {
  return request('/api/account/logout', token, { method: 'POST' });
}

export function getOwnerSettings(token) {
  return request('/api/account/settings', token);
}

export function updateOwnerSettings(token, changes) {
  return request('/api/account/settings', token, {
    method: 'PATCH', body: JSON.stringify(changes),
  });
}

export function getOwnerSettingsAudit(token, limit = 20) {
  return request(`/api/account/settings/audit?limit=${encodeURIComponent(limit)}`, token);
}

export function changeOwnerPassword(token, { currentPassword, newPassword }) {
  return request('/api/account/password/change', token, {
    method: 'POST', body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}

export function getWhatsAppStatus(token) {
  return request('/api/integrations/whatsapp', token);
}

export function getWhatsAppReadiness(token) {
  return request('/api/integrations/whatsapp/readiness', token);
}

export function connectWhatsApp(token, details) {
  return request('/api/integrations/whatsapp/connect', token, {
    method: 'POST', body: JSON.stringify(details),
  });
}

export function verifyWhatsApp(token) {
  return request('/api/integrations/whatsapp/verify', token, { method: 'POST' });
}

export function disconnectWhatsApp(token) {
  return request('/api/integrations/whatsapp', token, { method: 'DELETE' });
}

export function getWhapiStatus(token) {
  return request('/api/integrations/whapi', token);
}

export function getWhapiReadiness(token) {
  return request('/api/integrations/whapi/readiness', token);
}

export function connectWhapi(token, accessToken) {
  return request('/api/integrations/whapi/connect', token, {
    method: 'POST', body: JSON.stringify({ access_token: accessToken }),
  });
}

export function verifyWhapi(token) {
  return request('/api/integrations/whapi/verify', token, { method: 'POST' });
}

export function getWhapiWebhookStatus(token) {
  return request('/api/integrations/whapi/webhook', token);
}

export function configureWhapiWebhook(token, webhookUrl) {
  return request('/api/integrations/whapi/webhook', token, {
    method: 'POST', body: JSON.stringify({ webhook_url: webhookUrl }),
  });
}

export function disconnectWhapi(token) {
  return request('/api/integrations/whapi', token, { method: 'DELETE' });
}

export function sendOwnerRequest({ token, message, conversationId, reviewAgents = false, clientRequestId }) {
  return request('/api/owner/chat', token, {
    method: 'POST',
    body: JSON.stringify({
      message,
      ...(conversationId ? { conversation_id: conversationId } : {}),
      ...(reviewAgents ? { review_agents: true } : {}),
      ...(clientRequestId ? { client_request_id: clientRequestId } : {}),
    }),
  });
}

export function createOwnerChatProduct({ token, name, priceCents, stockQty, imageMime, imageBase64, clientRequestId, conversationId }) {
  return request('/api/owner/chat/products', token, {
    method: 'POST',
    body: JSON.stringify({ name, price_cents: priceCents, stock_qty: stockQty,
      image_mime: imageMime, image_base64: imageBase64,
      client_request_id: clientRequestId,
      ...(conversationId ? { conversation_id: conversationId } : {}),
    }),
  });
}

export function getOwnerPendingReview({ token, conversationId }) {
  return request(`/api/owner/chat/pending?conversation_id=${encodeURIComponent(conversationId)}`, token);
}

export function getOwnerActionApprovals({ token, conversationId }) {
  return request(`/api/owner/chat/approvals?conversation_id=${encodeURIComponent(conversationId)}`, token);
}

export function decideOwnerActionApproval({ token, approvalId, decision, reason }) {
  return request(`/api/owner/chat/approvals/${encodeURIComponent(approvalId)}/decision`, token, {
    method: 'POST',
    body: JSON.stringify({ decision, ...(reason ? { reason } : {}) }),
  });
}

export function getOwnerChatTraces({ token, conversationId }) {
  return request(`/api/owner/chat/traces?conversation_id=${encodeURIComponent(conversationId)}`, token);
}

export function getOwnerChatCheckpoints({ token, conversationId }) {
  return request(`/api/owner/chat/checkpoints?conversation_id=${encodeURIComponent(conversationId)}`, token);
}

export function resumeOwnerReview({ token, conversationId, decision, agentCode, editedText }) {
  return request('/api/owner/chat/resume', token, {
    method: 'POST',
    body: JSON.stringify({
      conversation_id: conversationId,
      decision,
      agent_code: agentCode,
      ...(decision === 'edit' ? { edited_text: editedText } : {}),
    }),
  });
}

export function getOwnerHistory({ token, conversationId }) {
  return request(`/api/owner/chat/history?conversation_id=${encodeURIComponent(conversationId)}`, token);
}

export function getOwnerChatConversations({ token, limit = 50, offset = 0 }) {
  return request(`/api/owner/chat/conversations?limit=${encodeURIComponent(limit)}&offset=${encodeURIComponent(offset)}`, token);
}

export function renameOwnerChat({ token, conversationId, title }) {
  return request(`/api/owner/chat/conversations/${encodeURIComponent(conversationId)}`, token, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  });
}

export function getAgentEvents(token) {
  return request('/api/owner/events', token);
}

// Customer inbox (UC-3). All owner endpoints reuse the UC-1 session token.
export function getConversations(token) {
  return request('/api/conversations', token);
}

export function getCustomerComplaints(token) {
  return request('/api/customer-complaints', token);
}

export function getConversation(token, conversationId) {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}`, token);
}

export function handoverConversation(token, conversationId, mode) {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}/handover`, token, {
    method: 'POST', body: JSON.stringify({ mode }),
  });
}

export function sendConversationReply(token, conversationId, body) {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}/messages`, token, {
    method: 'POST', body: JSON.stringify(body),
  });
}

export function eraseCustomerConversation(token, conversationId, acknowledgeUncertainDelivery = false, scope = 'conversation') {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}/erase`, token, {
    method: 'POST', body: JSON.stringify({
      confirmation: 'ERASE',
      scope,
      ...(acknowledgeUncertainDelivery ? { acknowledge_uncertain_delivery: true } : {}),
    }),
  });
}

export function simulateCustomerMessage(token, body) {
  return request('/api/demo/messages', token, { method: 'POST', body: JSON.stringify(body) });
}

// Customer storefront: independently authenticated visitors, never owner tokens.
export function getStorefront() {
  return request('/api/storefront', null);
}

export function startStorefrontSession() {
  return request('/api/storefront/sessions', null, { method: 'POST' });
}

export function endStorefrontSession(token) {
  return request('/api/storefront/sessions/logout', token, { method: 'POST' });
}

export function signupStorefrontCustomer({ name, email, password }) {
  return request('/api/storefront/accounts/signup', null, {
    method: 'POST', body: JSON.stringify({ name, email, password }),
  });
}

export function loginStorefrontCustomer({ email, password }) {
  return request('/api/storefront/accounts/login', null, {
    method: 'POST', body: JSON.stringify({ email, password }),
  });
}

export function getStorefrontCustomer(token) {
  return request('/api/storefront/accounts/me', token);
}

export function logoutStorefrontCustomer(token) {
  return request('/api/storefront/accounts/logout', token, { method: 'POST' });
}

export function getStorefrontConversation(customerToken) {
  return request('/api/storefront/conversation', customerToken);
}

export function sendStorefrontMessage(customerToken, body) {
  return request('/api/storefront/messages', customerToken, { method: 'POST', body: JSON.stringify(body) });
}

export function sendStorefrontAssistantMessage(customerToken, body) {
  return request('/api/storefront/assistant/messages', customerToken, { method: 'POST', body: JSON.stringify(body) });
}

export function requestStorefrontOrder(customerToken, body) {
  return request('/api/storefront/order-requests', customerToken, { method: 'POST', body: JSON.stringify(body) });
}

export function createStorefrontCheckoutDraft(customerToken, body) {
  return request('/api/storefront/checkout/drafts', customerToken, { method: 'POST', body: JSON.stringify(body) });
}

export function confirmStorefrontCheckout(customerToken, orderId) {
  return request(`/api/storefront/checkout/${encodeURIComponent(orderId)}/confirm`, customerToken, { method: 'POST' });
}

export function getStorefrontOrders(customerToken) {
  return request('/api/storefront/orders', customerToken);
}

export function cancelStorefrontOrder(customerToken, orderId) {
  return request(`/api/storefront/orders/${encodeURIComponent(orderId)}/cancel`, customerToken, { method: 'POST' });
}

export function discardStorefrontDraft(customerToken, orderId) {
  return request(`/api/storefront/orders/${encodeURIComponent(orderId)}/discard`, customerToken, { method: 'POST' });
}

export function requestStorefrontReturn(customerToken, orderId, kind, reason) {
  return request(`/api/storefront/orders/${encodeURIComponent(orderId)}/returns`, customerToken, {
    method: 'POST', body: JSON.stringify({ kind, reason }),
  });
}

export function editStorefrontDraft(customerToken, orderId, body) {
  return request(`/api/storefront/orders/${encodeURIComponent(orderId)}/draft`, customerToken, {
    method: 'PATCH', body: JSON.stringify(body),
  });
}

// Public product reviews remain readable without a customer session.
export function getStorefrontProductReviews(productId, customerToken = null, offset = 0) {
  return request(`/api/storefront/products/${encodeURIComponent(productId)}/reviews?limit=20&offset=${encodeURIComponent(offset)}`, customerToken);
}

export function submitStorefrontProductReview(customerToken, productId, body) {
  return request(`/api/storefront/products/${encodeURIComponent(productId)}/reviews`, customerToken, {
    method: 'POST', body: JSON.stringify(body),
  });
}

export function deleteStorefrontProductReview(customerToken, productId) {
  return request(`/api/storefront/products/${encodeURIComponent(productId)}/reviews/me`, customerToken, { method: 'DELETE' });
}

// UC-4 preserves the validated standalone orders API, but uses UC-1 sessions.
export function getOrderProducts(token) {
  return request('/api/products', token);
}

export function addOrderProduct(token, body) {
  return request('/api/products', token, { method: 'POST', body: JSON.stringify(body) });
}

export function deleteOrderProduct(token, productId) {
  return request(`/api/products/${encodeURIComponent(productId)}`, token, { method: 'DELETE' });
}

// Media paths come from our backend. Do not turn arbitrary product data into
// an external image/video request or leak a customer's browser to another host.
export function productMediaUrl(path) {
  return typeof path === 'string' && /^\/api\/products\/[a-f0-9]{16,32}\/media\/(image|video)$/i.test(path)
    ? `${API_BASE_URL}${path}` : '';
}

export function uploadProductMedia(token, productId, kind, file) {
  if (!/^[a-f0-9]{16,32}$/i.test(productId) || !['image', 'video'].includes(kind) || !(file instanceof File)) {
    throw new Error('Choose a product and valid media file to upload.');
  }
  return request(`/api/products/${encodeURIComponent(productId)}/media/${kind}`, token, {
    method: 'POST', body: file, headers: { 'Content-Type': file.type },
  });
}

export function addProductStock(token, productId, quantity) {
  return request(`/api/products/${encodeURIComponent(productId)}/restock`, token, {
    method: 'POST', body: JSON.stringify({ quantity }),
  });
}

export function getOrders(token) {
  return request('/api/orders', token);
}

export function getOrderFinance(token) {
  return request('/api/finance', token);
}

export function getOrderAudit(token) {
  return request('/api/audit', token);
}

export function getOrderNotifications(token) {
  return request('/api/notifications', token);
}

export function getLocalDemoStatus() {
  return request('/api/health', null);
}

export function getSafepaySandboxStatus(token) {
  return request('/api/integrations/safepay/status', token);
}

export function startSafepaySandboxCheckout(token, orderId) {
  return request(`/api/orders/${encodeURIComponent(orderId)}/safepay-checkout`, token, {
    method: 'POST',
  });
}

export function reconcileSafepaySandboxCheckout(token, orderId) {
  return request(`/api/orders/${encodeURIComponent(orderId)}/safepay-reconcile`, token, {
    method: 'POST',
  });
}

export function simulateSandboxPayment(token, orderId, outcome, attemptKey) {
  return request(`/api/orders/${encodeURIComponent(orderId)}/sandbox-payment`, token, {
    method: 'POST', body: JSON.stringify({ outcome, attempt_key: attemptKey }),
  });
}

export function createOrderDraft(token, body) {
  return request('/api/orders/drafts', token, { method: 'POST', body: JSON.stringify(body) });
}

export function editOrderDraft(token, orderId, body) {
  return request(`/api/orders/${encodeURIComponent(orderId)}/draft`, token, { method: 'PATCH', body: JSON.stringify(body) });
}

export function sendOrderAction(token, path, body = {}) {
  return request(path, token, { method: 'POST', body: JSON.stringify(body) });
}

export const getTcsStatus = (token) => request('/api/integrations/tcs/status', token);
export const bookTcsOrder = (token, id, payload) => request(`/api/orders/${encodeURIComponent(id)}/tcs/book`, token, {method: 'POST', body: JSON.stringify(payload)});
export const trackTcsOrder = (token, id) => request(`/api/orders/${encodeURIComponent(id)}/tcs/track`, token);
export const cancelTcsOrder = (token, id) => request(`/api/orders/${encodeURIComponent(id)}/tcs/cancel`, token, {method: 'POST'});

export const reconcileTcsOrder = (token, id) => request(`/api/orders/${encodeURIComponent(id)}/tcs/reconcile`, token, {method: 'POST'});

export const connectSavedWhatsApp = (token) => request('/api/integrations/whatsapp/connect-saved', token, { method: 'POST' });

export const resolveTcsCancellation = (token, id, payload) => request(`/api/orders/${encodeURIComponent(id)}/tcs/resolve-cancellation`, token, { method: 'POST', body: JSON.stringify(payload) });


export function getOwnerSignupStatus() {
  return request('/api/account/signup-status', null, { cache: 'no-store' });
}

export function requestCustomerPasswordReset(email) {
  return request('/api/storefront/accounts/password-reset/request', null, {
    method: 'POST', body: JSON.stringify({ email }),
  });
}

export function confirmCustomerPasswordReset(body) {
  return request('/api/storefront/accounts/password-reset/confirm', null, {
    method: 'POST', body: JSON.stringify(body),
  });
}
