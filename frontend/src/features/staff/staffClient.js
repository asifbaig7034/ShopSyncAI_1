const API_URL = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

async function staffRequest(path, token, method = 'GET', body) {
  let response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    throw new Error('Cannot reach the backend. Check that FastAPI is running.');
  }
  const raw = await response.text();
  let data = {};
  if (raw) {
    try { data = JSON.parse(raw); } catch { throw new Error('Invalid backend response.'); }
  }
  if (!response.ok) {
    const detail = data.detail || `Request failed (${response.status}).`;
    throw new Error(Array.isArray(detail) ? detail.map((item) => item.msg || String(item)).join('; ') : String(detail));
  }
  return data;
}

export const staffAdmin = {
  list: (ownerToken) => staffRequest('/api/staff', ownerToken),
  invite: (ownerToken, email, permissions) => staffRequest('/api/staff/invitations', ownerToken, 'POST', { email, permissions }),
  deactivate: (ownerToken, id) => staffRequest(`/api/staff/${encodeURIComponent(id)}/deactivate`, ownerToken, 'POST'),
};

export const staffAccount = {
  signup: (details) => staffRequest('/api/staff/signup', null, 'POST', details),
  login: (email, password) => staffRequest('/api/staff/login', null, 'POST', { email, password }),
  requestReset: (email) => staffRequest('/api/staff/password-reset/request', null, 'POST', { email }),
  confirmReset: (email, code, password) => staffRequest('/api/staff/password-reset/confirm', null, 'POST', { email, code, password }),
  me: (token) => staffRequest('/api/staff/me', token),
  logout: (token) => staffRequest('/api/staff/logout', token, 'POST'),
  products: (token) => staffRequest('/api/staff/products', token),
  orders: (token) => staffRequest('/api/staff/orders', token),
  restock: (token, productId, quantity) => staffRequest(`/api/staff/products/${encodeURIComponent(productId)}/restock`, token, 'POST', { quantity }),
  ship: (token, orderId) => staffRequest(`/api/staff/orders/${encodeURIComponent(orderId)}/ship`, token, 'POST'),
};
