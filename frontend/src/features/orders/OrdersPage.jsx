import { useEffect, useRef, useState } from 'react';
import { addOrderProduct, addProductStock, deleteOrderProduct, editOrderDraft, getLocalDemoStatus, getOrderAudit, getOrderFinance, getOrderNotifications, getOrderProducts, getOrders, getSafepaySandboxStatus, reconcileSafepaySandboxCheckout, sendOrderAction, simulateSandboxPayment, startSafepaySandboxCheckout } from '../../api/client.js';
import ProductMediaEditor from './ProductMediaEditor.jsx';
import ManualOrderForm from './ManualOrderForm.jsx';
import TcsShipment from './TcsShipment.jsx';
import { productMediaLabel, uploadSelectedMedia, validateProductMedia } from './productMedia.js';
import './product-media.css';
import './orders-overview.css';

const makeId = () => globalThis.crypto?.randomUUID?.() || `local-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const asMoney = (cents) => `PKR ${(Number(cents || 0) / 100).toLocaleString('en-PK', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const paymentLabel = (method) => ({ SANDBOX_CARD: 'Local test card (no real money)', SAFEPAY_SANDBOX: 'Safepay sandbox (test checkout)' })[method] || method;
const paymentStatusLabel = (status) => ({ PAID_SANDBOX: 'Paid (local simulation)', REFUNDED_SANDBOX: 'Refunded (local simulation)', PAID_SAFEPAY_TEST: 'Paid (Safepay TEST MODE)', REFUND_REQUIRES_MANUAL_ACTION: 'Refund needs manual provider action', UNPAID: 'Unpaid' })[status] || status?.replaceAll('_', ' ') || 'Unknown';
const noticeStatusDetail = {
  PENDING: 'Local notice; not sent', QUEUED: 'Eligible for live delivery',
  ACCEPTED: 'Meta accepted; delivery not confirmed', SENT: 'Sent; delivery not confirmed',
  DELIVERED: 'Delivered by Meta', READ: 'Read receipt received',
  FAILED: 'Delivery failed; owner follow-up needed',
  EXPIRED: 'Live reply window expired; owner follow-up needed',
  UNCERTAIN: 'Delivery uncertain; check Meta before resending',
};
const safepayReadinessText = {
  checking: 'Safepay TEST MODE: checking backend setup...',
  ready: 'Safepay TEST MODE: ready for test checkout.',
  disabled: 'Safepay TEST MODE: disabled. Enable it on the backend and check private sandbox keys and webhook secret.',
  incomplete: 'Safepay TEST MODE: setup incomplete. Check private sandbox API keys and webhook secret on the backend.',
  demo_off: 'Safepay TEST MODE: local demo mode is off; test checkout is disabled.',
  unavailable: 'Safepay TEST MODE: backend status could not be checked. Test checkout is unavailable.',
};

function checkedSafepayUrl(value) {
  let url;
  try { url = new URL(value); }
  catch { throw new Error('Safepay returned an invalid checkout URL.'); }
  if (url.origin !== 'https://sandbox.api.getsafepay.com' || url.pathname !== '/embedded/' || url.searchParams.get('environment') !== 'sandbox'
    || url.searchParams.get('source') !== 'hosted' || !url.searchParams.get('tracker') || !url.searchParams.get('tbt')
    || url.username || url.password || url.hash) {
    throw new Error('Safepay returned an unexpected sandbox checkout URL. The link was not opened.');
  }
  return url.href;
}

export default function OrdersPage({ token, view = 'orders' }) {
  const [products, setProducts] = useState([]);
  const [orders, setOrders] = useState([]);
  const [finance, setFinance] = useState(null);
  const [audit, setAudit] = useState([]);
  const [notifications, setNotifications] = useState([]);
  const [activityError, setActivityError] = useState('');
  const [productForm, setProductForm] = useState({ sku: '', name: '', price: '', stock: '' });
  const [imageFile, setImageFile] = useState(null);
  const [videoFile, setVideoFile] = useState(null);
  const [savedProductId, setSavedProductId] = useState('');
  const [pendingUploads, setPendingUploads] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState(() => new URLSearchParams(window.location.search).get('safepay') === 'return'
    ? 'Back from Safepay TEST MODE. Open Orders and refresh; only a verified webhook can confirm the payment.'
    : '');
  const [sandboxEnabled, setSandboxEnabled] = useState(false);
  const [safepayReady, setSafepayReady] = useState(false);
  const [safepayReadiness, setSafepayReadiness] = useState('checking');
  const [safepayCheckoutLinks, setSafepayCheckoutLinks] = useState({});
  const paymentAttemptKeys = useRef({});
  const imageInput = useRef(null);
  const videoInput = useRef(null);

  function setActivity([summary, history, messages]) {
    setFinance(summary.status === 'fulfilled' && Number.isFinite(summary.value?.booked_net_cents)
      ? summary.value : null);
    setAudit(history.status === 'fulfilled' && Array.isArray(history.value) ? history.value.slice(0, 30) : []);
    setNotifications(messages.status === 'fulfilled' && Array.isArray(messages.value) ? messages.value.slice(0, 30) : []);
    setActivityError([summary, history, messages].some((item) => item.status === 'rejected')
      ? 'Some order activity could not load. Refresh to try again.' : '');
  }

  async function refresh() {
    const extras = Promise.allSettled([getOrderFinance(token), getOrderAudit(token), getOrderNotifications(token)]);
    const [catalogue, result] = await Promise.all([getOrderProducts(token), getOrders(token)]);
    setProducts(Array.isArray(catalogue) ? catalogue : catalogue.items || []);
    setOrders(Array.isArray(result) ? result : result.items || []);
    setActivity(await extras);
  }

  useEffect(() => {
    let active = true;
    setFinance(null);
    setAudit([]);
    setNotifications([]);
    setActivityError('');
    Promise.all([getOrderProducts(token), getOrders(token)]).then(([catalogue, result]) => {
      if (!active) return;
      setProducts(Array.isArray(catalogue) ? catalogue : catalogue.items || []);
      setOrders(Array.isArray(result) ? result : result.items || []);
    }).catch((cause) => { if (active) setError(cause.message); });
    Promise.allSettled([getOrderFinance(token), getOrderAudit(token), getOrderNotifications(token)])
      .then((results) => { if (active) setActivity(results); });
    return () => { active = false; };
  }, [token]);

  useEffect(() => {
    let active = true;
    Promise.allSettled([getLocalDemoStatus(), getSafepaySandboxStatus(token)]).then(([demo, safepay]) => {
      if (!active) return;
      const localDemo = demo.status === 'fulfilled' && demo.value.local_demo === true;
      setSandboxEnabled(localDemo);
      const ready = localDemo && safepay.status === 'fulfilled' && safepay.value.enabled === true && safepay.value.ready === true;
      setSafepayReady(ready);
      setSafepayReadiness(demo.status !== 'fulfilled' || safepay.status !== 'fulfilled' ? 'unavailable'
        : !localDemo ? 'demo_off' : ready ? 'ready' : safepay.value.enabled === true ? 'incomplete' : 'disabled');
    });
    return () => { active = false; };
  }, [token]);

  async function perform(action, success = 'Action saved.') {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await action();
      setNotice(success);
      try { await refresh(); }
      catch (cause) { setError(`Action saved, but orders could not refresh: ${cause.message}`); }
    }
    catch (cause) { setError(cause.message); }
    finally { setBusy(false); }
  }

  function selectProductFile(event, kind) {
    const file = event.target.files?.[0] || null;
    const invalid = validateProductMedia(file, kind);
    setError(invalid);
    if (invalid) {
      event.target.value = '';
      if (kind === 'image') setImageFile(null);
      else setVideoFile(null);
      return;
    }
    if (kind === 'image') setImageFile(file);
    else setVideoFile(file);
  }

  async function submitProduct(event) {
    event.preventDefault();
    if (busy) return;
    const cents = Math.round(Number(productForm.price) * 100);
    if (!Number.isSafeInteger(cents) || cents < 0 || !Number.isInteger(Number(productForm.stock)) || Number(productForm.stock) < 0) { setError('Enter a valid price and stock quantity.'); return; }
    setBusy(true);
    setError('');
    setNotice('');
    setSavedProductId('');
    let createdProductId = '';
    try {
      const product = await addOrderProduct(token, { sku: productForm.sku.trim(), name: productForm.name.trim(), price_cents: cents, stock_qty: Number(productForm.stock) });
      const productId = product.id;
      createdProductId = productId;
      const hadSelectedMedia = Boolean(imageFile || videoFile);
      setSavedProductId(productId);
      // Clear the new-product form immediately: a media failure must not cause
      // another POST /api/products and a duplicate product on retry.
      setProductForm({ sku: '', name: '', price: '', stock: '' });
      setImageFile(null);
      setVideoFile(null);
      if (imageInput.current) imageInput.current.value = '';
      if (videoInput.current) videoInput.current.value = '';
      const { failed, errors } = await uploadSelectedMedia(token, productId, { image: imageFile, video: videoFile });
      if (Object.keys(failed).length) setPendingUploads((current) => ({ ...current, [productId]: failed }));
      setNotice(`Product saved with unique ID ${productId}. ${errors.length ? 'Media still needs uploading.' : hadSelectedMedia ? 'Selected picture/video uploaded.' : ''}`);
      if (errors.length) setError(`Product ${productId} was saved. ${errors.join(' · ')}. Use Retry media below; do not add the product again.`);
      try { await refresh(); }
      catch (cause) { setError(`Product ${productId} was saved, but the product list could not refresh: ${cause.message}`); }
    } catch (cause) { setError(createdProductId
      ? `Product ${createdProductId} was saved, but uploading could not finish: ${cause.message}. Refresh Products and upload media to that ID.`
      : cause.status ? cause.message : `Product status is uncertain: ${cause.message}. Refresh Products before trying to add it again.`); }
    finally { setBusy(false); }
  }

  async function retryProductMedia(productId) {
    if (busy || !pendingUploads[productId]) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { failed, errors } = await uploadSelectedMedia(token, productId, pendingUploads[productId]);
      setPendingUploads((current) => {
        const next = { ...current };
        if (Object.keys(failed).length) next[productId] = failed;
        else delete next[productId];
        return next;
      });
      if (errors.length) setError(`Product ${productId} is saved. ${errors.join(' · ')}. Try uploading media again.`);
      else setNotice(`Media uploaded to existing product ${productId}.`);
      try { await refresh(); }
      catch (cause) { setError(`Media upload completed, but the list could not refresh: ${cause.message}`); }
    } finally { setBusy(false); }
  }

  function removeProduct(product) {
    if (busy || !window.confirm(`Remove ${product.name} (${product.sku || product.id}) from the customer catalogue? Existing order records remain available.`)) return;
    perform(async () => {
      await deleteOrderProduct(token, product.id);
      setPendingUploads((current) => {
        const next = { ...current };
        delete next[product.id];
        return next;
      });
      setSavedProductId((current) => current === product.id ? '' : current);
    }, 'Product removed from the catalogue. Existing orders remain available.');
  }

  function orderAction(action, order) {
    if (busy) return;
    const paidSafepayTestOrder = order.payment_method === 'SAFEPAY_SANDBOX' && order.payment_status === 'PAID_SAFEPAY_TEST';
    if (action === 'edit') {
      const otherItems = (order.items || []).slice(1);
      const sku = window.prompt(otherItems.length ? 'Edit first item SKU (other items are kept):' : 'Product SKU:', order.items?.[0]?.sku || '');
      if (sku === null) return;
      const product = products.find((item) => item.sku?.toUpperCase() === sku.trim().toUpperCase());
      if (!product) { setError('Product SKU was not found.'); return; }
      if (otherItems.some((item) => item.product_id === product.id)) {
        setError('This product is already another item in this draft. Choose a different SKU.');
        return;
      }
      const quantity = window.prompt('Quantity:', String(order.items?.[0]?.quantity || 1));
      if (quantity === null) return;
      const address = window.prompt('Delivery address:', order.delivery_address || '');
      if (address === null) return;
      const payment = window.prompt(`Payment method: COD, BANK_TRANSFER${sandboxEnabled && order.channel === 'owner' ? ', SANDBOX_CARD (local test only)' : ''}${safepayReady && order.channel === 'owner' ? ', SAFEPAY_SANDBOX (Safepay test checkout)' : ''}`, order.payment_method || 'COD');
      if (payment === null) return;
      const allowed = ['COD', 'BANK_TRANSFER'];
      if (sandboxEnabled && order.channel === 'owner') allowed.push('SANDBOX_CARD');
      if (safepayReady && order.channel === 'owner') allowed.push('SAFEPAY_SANDBOX');
      if (!Number.isInteger(Number(quantity)) || Number(quantity) < 1 || Number(quantity) > 100 || !address.trim() || !allowed.includes(payment.trim().toUpperCase())) {
        setError('Provide a quantity from 1 to 100, delivery address, and valid payment method.');
        return;
      }
      const items = [{ product_id: product.id, quantity: Number(quantity) },
        ...otherItems.map((item) => ({ product_id: item.product_id, quantity: item.quantity }))];
      perform(() => editOrderDraft(token, order.id, { items, delivery_address: address.trim(), payment_method: payment.trim().toUpperCase() }), 'Draft updated. Review it with the customer before confirming.');
      return;
    }
    let route = `/api/orders/${encodeURIComponent(order.id)}/${action}`;
    let payload = {};
    if (action === 'cancel' && !window.confirm(paidSafepayTestOrder
      ? 'Cancel this unshipped test order and restore its stock? A Safepay sandbox provider refund is NOT automatic; perform it separately in the Safepay sandbox dashboard.'
      : 'Cancel this unshipped order and restore its stock?')) return;
    if (action === 'confirm' && !window.confirm('Customer reviewed the order summary and confirmed this order?')) return;
    if (action === 'ship' && !window.confirm('Mark this order as shipped?')) return;
    if (action === 'approve-risk' || action === 'reject-risk') {
      route = `/api/orders/${encodeURIComponent(order.id)}/risk-decision`;
      payload = { approve: action === 'approve-risk', reason: window.prompt(action === 'reject-risk' ? 'Reason for rejecting this order (required):' : 'Decision note (optional):', '') };
      if (payload.reason === null || (action === 'reject-risk' && !payload.reason.trim())) return;
    }
    if (action === 'return' || action === 'refund') {
      const reason = window.prompt('Customer reason for the request:', '');
      if (!reason?.trim()) return;
      route = `/api/orders/${encodeURIComponent(order.id)}/returns`;
      payload = { kind: action.toUpperCase(), reason: reason.trim() };
    }
    if (action === 'approve-return' || action === 'reject-return') {
      const reason = window.prompt(action === 'reject-return' ? 'Reason for rejection (required):' : 'Decision note (optional):', '');
      if (reason === null || (action === 'reject-return' && !reason.trim())) return;
      if (action === 'approve-return' && paidSafepayTestOrder && order.return_request?.kind === 'REFUND'
          && !window.confirm('Approve this local refund request? A Safepay sandbox provider refund is NOT automatic; perform it separately in the Safepay sandbox dashboard.')) return;
      route = `/api/returns/${encodeURIComponent(order.return_request.id)}/decision`;
      payload = { approve: action === 'approve-return', reason: reason.trim() };
    }
    if (action === 'accept-item' || action === 'reject-item') {
      const reason = action === 'reject-item' ? window.prompt('Reason for rejecting the returned item (required):', '') : '';
      if (reason === null || (action === 'reject-item' && !reason.trim())) return;
      if (action === 'accept-item' && paidSafepayTestOrder
          && !window.confirm('Accept the item and record a local refund? A Safepay sandbox provider refund is NOT automatic; perform it separately in the Safepay sandbox dashboard.')) return;
      route = `/api/returns/${encodeURIComponent(order.return_request.id)}/inspect`;
      payload = { accept: action === 'accept-item', reason: reason.trim() };
    }
    perform(() => sendOrderAction(token, route, payload));
  }

  function testPayment(order, outcome) {
    if (!sandboxEnabled || busy) return;
    const attempt = `${order.id}:${outcome}`;
    // Keep the key when delivery is uncertain; a retry then cannot charge the local ledger twice.
    if (!paymentAttemptKeys.current[attempt]) paymentAttemptKeys.current[attempt] = makeId();
    perform(async () => {
      try {
        await simulateSandboxPayment(token, order.id, outcome, paymentAttemptKeys.current[attempt]);
        delete paymentAttemptKeys.current[attempt];
      } catch (cause) {
        // A definitive client rejection cannot have recorded the attempt. Retry with a fresh key.
        if (cause.status >= 400 && cause.status < 500) delete paymentAttemptKeys.current[attempt];
        throw cause;
      }
    }, outcome === 'success' ? 'Local test payment succeeded. No real money was collected.' : 'Local test payment declined. No real money was collected.');
  }

  async function prepareSafepayCheckout(order) {
    if (!safepayReady || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await startSafepaySandboxCheckout(token, order.id);
      // Never navigate to a provider-controlled or arbitrary URL returned by the API.
      const checkoutUrl = checkedSafepayUrl(result.checkout_url);
      setSafepayCheckoutLinks((current) => ({ ...current, [order.id]: checkoutUrl }));
      setNotice('Checkout link ready. Open it in a new tab and keep this owner tab open; return here and Refresh after the test. Only the signed webhook can confirm payment.');
    } catch (cause) {
      setError(cause.message);
    } finally {
      setBusy(false);
    }
  }

  function actionsFor(order) {
    const buttons = [];
    const add = (key, label) => buttons.push(<button className="button button--quiet" type="button" key={key} disabled={busy} onClick={() => orderAction(key, order)}>{label}</button>);
    const safepayCheckoutNeedsResolution = order.payment_method === 'SAFEPAY_SANDBOX' && ['PENDING', 'REVIEW'].includes(order.safepay_checkout?.status);
    if (order.status === 'DRAFT' && order.channel === 'owner') { add('edit', 'Edit draft'); add('confirm', 'Confirm'); }
    if (order.status === 'RISK_HOLD') { add('approve-risk', 'Approve order'); add('reject-risk', 'Reject order'); }
    if (['DRAFT', 'RISK_HOLD', 'CONFIRMED'].includes(order.status) && !safepayCheckoutNeedsResolution) add('cancel', 'Cancel');
    if (order.status === 'CONFIRMED' && (
      (order.payment_method !== 'SANDBOX_CARD' && order.payment_method !== 'SAFEPAY_SANDBOX')
      || (order.payment_method === 'SANDBOX_CARD' && order.payment_status === 'PAID_SANDBOX')
      || (order.payment_method === 'SAFEPAY_SANDBOX' && order.payment_status === 'PAID_SAFEPAY_TEST')
    )) add('ship', 'Mark shipped');
    if (sandboxEnabled && order.status === 'CONFIRMED' && order.channel === 'owner' && order.payment_method === 'SANDBOX_CARD' && order.payment_status === 'UNPAID' && Number(order.total_cents) > 0) {
      buttons.push(<button className="button button--secondary" type="button" key="test-success" disabled={busy} onClick={() => testPayment(order, 'success')}>Simulate paid</button>);
      buttons.push(<button className="button button--quiet" type="button" key="test-decline" disabled={busy} onClick={() => testPayment(order, 'decline')}>Simulate declined</button>);
    }
    if (safepayReady && order.status === 'CONFIRMED' && order.channel === 'owner' && order.payment_method === 'SAFEPAY_SANDBOX' && order.payment_status === 'UNPAID' && order.safepay_checkout?.status !== 'REVIEW' && Number(order.total_cents) > 0) {
      buttons.push(<button className="button button--secondary" type="button" key="safepay-test" disabled={busy} onClick={() => prepareSafepayCheckout(order)}>{safepayCheckoutLinks[order.id] ? 'Refresh Safepay checkout link' : 'Prepare Safepay test checkout'}</button>);
      if (safepayCheckoutLinks[order.id]) {
        buttons.push(<a className="button button--secondary" key="safepay-open" href={safepayCheckoutLinks[order.id]} target="_blank" rel="noopener noreferrer">Open Safepay TEST MODE ↗</a>);
      }
    }
    if (safepayReady && order.payment_method === 'SAFEPAY_SANDBOX' && order.safepay_checkout?.status === 'PENDING' && order.status === 'CONFIRMED') {
      buttons.push(<button className="button button--quiet" type="button" key="safepay-reconcile" disabled={busy} onClick={() => perform(() => reconcileSafepaySandboxCheckout(token, order.id), 'Safepay test status checked. Review the order status below.')}>Check Safepay status</button>);
    }
    if (['CONFIRMED', 'SHIPPED'].includes(order.status) && !order.return_request) { add('return', 'Request return'); add('refund', 'Request refund'); }
    if (order.return_request?.status === 'PENDING') { add('approve-return', 'Approve request'); add('reject-return', 'Reject request'); }
    if (order.return_request?.status === 'APPROVED_AWAITING_RECEIPT') { add('accept-item', 'Item accepted'); add('reject-item', 'Item rejected'); }
    return buttons;
  }

  return <div className="feature-page commerce-module" data-view={view} aria-label={view === 'products' ? 'Owner products workspace' : 'Owner orders workspace'}>
    {error && <div className="feature-error" role="alert">{error}</div>}
    {notice && <div className="feature-success" role="status">{notice}</div>}
    <div className="feature-tools"><p>New orders with fraud scores at or below the threshold confirm after the customer or owner confirms details. Scores above it wait for your decision; return and refund requests also need review.{sandboxEnabled && <> Local test payments are simulated here and never contact a provider.</>}{safepayReady && <> Safepay TEST MODE uses the external test checkout; only its verified webhook updates payment status.</>}</p><button type="button" className="button button--quiet" disabled={busy} onClick={() => perform(() => refresh(), 'Orders updated.')}>Refresh</button></div>
    <section className="orders-overview" aria-label="Order summary">
      <div><span>Orders</span><strong>{orders.length}</strong></div>
      <div><span>Awaiting review</span><strong>{orders.filter((order) => order.status === 'RISK_HOLD').length}</strong></div>
      <div><span>Open returns</span><strong>{orders.filter((order) => ['PENDING', 'APPROVED_AWAITING_RECEIPT'].includes(order.return_request?.status)).length}</strong></div>
      <div><span>Booked net sales</span><strong>{finance ? asMoney(finance.booked_net_cents) : '—'}</strong><small>Ledger bookings, not collected payments</small></div>
    </section>
    <div className={`payment-readiness ${safepayReadiness === 'ready' ? 'feature-success' : 'feature-note'}`} role="status">{safepayReadinessText[safepayReadiness]}</div>
    <div className="orders-forms">
      <ManualOrderForm token={token} products={products} disabled={busy} sandboxEnabled={sandboxEnabled} safepayReady={safepayReady} onCreated={async (order) => { setNotice(`Draft ${order.id} saved. Review the details before confirming.`); await refresh(); }} />
      <details className="product-create-disclosure"><summary><span>Add a product</span><small>Name, price, stock and product media</small></summary>
      <form className="feature-form product-create-form" onSubmit={submitProduct}>
        <h3>Add product</h3>
        <p>Each product receives a unique, automatic ID. Leave SKU blank to generate one as well.</p>
        <label>SKU (optional)<input value={productForm.sku} onChange={(event) => setProductForm({ ...productForm, sku: event.target.value })} maxLength={32} placeholder="Generated if left blank" disabled={busy} /></label>
        <label>Name<input value={productForm.name} onChange={(event) => setProductForm({ ...productForm, name: event.target.value })} required maxLength={100} disabled={busy} /></label>
        <div className="feature-row"><label>Price (PKR)<input type="number" min="0" step="0.01" value={productForm.price} onChange={(event) => setProductForm({ ...productForm, price: event.target.value })} required disabled={busy} /></label><label>Stock<input type="number" min="0" step="1" value={productForm.stock} onChange={(event) => setProductForm({ ...productForm, stock: event.target.value })} required disabled={busy} /></label></div>
        <div className="product-media-fields">
          <label>{productMediaLabel('image')}<input ref={imageInput} type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => selectProductFile(event, 'image')} disabled={busy} /></label>
          <label>{productMediaLabel('video')}<input ref={videoInput} type="file" accept="video/mp4,video/webm" onChange={(event) => selectProductFile(event, 'video')} disabled={busy} /></label>
        </div>
        {savedProductId && <small>Last saved product ID: <code>{savedProductId}</code></small>}
        <button className="button button--primary" type="submit" disabled={busy}>{busy ? 'Saving…' : 'Add product'}</button>
      </form></details>

    </div>
    <section className="feature-section product-records"><h3>Products</h3>
      {Object.entries(pendingUploads).map(([productId, files]) => <div className="feature-note product-media-retry" key={productId}>
        <strong>Product ID: <code>{productId}</code></strong>
        <span>Product already saved. {Object.keys(files).join(' and ')} upload pending.</span>
        <button className="button button--secondary" type="button" disabled={busy} onClick={() => retryProductMedia(productId)}>Retry media upload</button>
      </div>)}
      {products.length === 0 ? <p className="feature-empty">No products yet.</p> : <div className="feature-list">{products.map((product) => <div className="feature-list-item" key={product.id}>
        <strong>{product.name} · {product.sku || 'No SKU'}</strong>
        <span>Product ID: <code className="product-id">{product.id}</code></span>
        <span>{asMoney(product.price_cents ?? Math.round(Number(product.price || 0) * 100))} · {product.stock_qty ?? product.stock_quantity ?? product.stock} available</span>
        <ProductMediaEditor token={token} product={product} disabled={busy} onUpdated={refresh} />
        <button type="button" className="button button--danger" disabled={busy} onClick={() => removeProduct(product)}>Remove product</button>
        <button type="button" className="button button--quiet" disabled={busy} onClick={() => { const quantity = window.prompt('Number of units to add:', '1'); if (quantity === null) return; if (!Number.isInteger(Number(quantity)) || Number(quantity) < 1) { setError('Enter a whole-number quantity greater than zero.'); return; } perform(() => addProductStock(token, product.id, Number(quantity)), 'Stock updated.'); }}>Restock</button>
      </div>)}</div>}
    </section>
    <section className="feature-section order-records"><h3>Orders</h3>{orders.length === 0 ? <p className="feature-empty">No placed orders yet. Customer web questions appear in the customer inbox.</p> : <div className="feature-list">{orders.map((order) => <article className="feature-list-item" key={order.id}><div className="feature-item-header"><strong>{order.id}</strong><span className="feature-status">{order.status?.replaceAll('_', ' ')}</span></div><span>{order.customer_name || order.customer_phone} · {asMoney(order.total_cents)} · {paymentLabel(order.payment_method)}</span><span>Payment status: {paymentStatusLabel(order.payment_status)}</span>{order.status === 'DRAFT' && order.channel !== 'owner' && <small>Waiting for the customer to review and confirm this order before a sale is booked.</small>}{order.status === 'RISK_HOLD' && <small>Owner approval is required while this order is on risk hold. No sale is booked yet.</small>}{order.payment_method === 'SAFEPAY_SANDBOX' && order.safepay_checkout?.status === 'PENDING' && <small>Safepay TEST MODE checkout started. Waiting for a signed webhook; Refresh orders after testing.</small>}{order.payment_method === 'SAFEPAY_SANDBOX' && order.safepay_checkout?.status === 'REVIEW' && <small>Safepay test payment needs manual review in the sandbox dashboard; do not retry checkout.</small>}<span>{(order.items || []).map((item) => `${item.quantity} × ${item.name}`).join(', ')} · {order.delivery_address}</span>{order.risk_score != null && <small>Risk: {order.risk_score}/100 · {(order.risk_reasons || []).join('; ')}</small>}{order.return_request && <small>{order.return_request.kind} · {order.return_request.status} · {order.return_request.reason}</small>}<TcsShipment token={token} order={order} onUpdated={refresh} /><div className="feature-actions">{actionsFor(order)}</div></article>)}</div>}</section>
    <section className="feature-section orders-activity" aria-label="Order activity">
      <h3>Order activity</h3>
      {activityError && <p className="feature-note" role="status">{activityError}</p>}
      <div className="orders-activity__columns">
        <div className="orders-activity__card">
          <h4>Order message queue</h4>
          <p>Signed live order notices send only when eligible and configured. Local/demo notices stay unsent; Meta accepting a message does not prove delivery.</p>
          {notifications.length ? <ul>{notifications.map((item) => <li key={item.id}>
            <strong>Order notification · {item.status || 'PENDING'}</strong>
            <small>{item.created_at || 'Time unavailable'} · {noticeStatusDetail[item.status] || 'Check the latest delivery status'}</small>
          </li>)}</ul> : <p>No saved order notifications.</p>}
        </div>
        <div className="orders-activity__card">
          <h4>Audit history</h4>
          {audit.length ? <ul>{audit.map((item) => <li key={item.id}>
            <strong>{item.event?.replaceAll('_', ' ') || 'Order action'}</strong>
            <small>{item.actor || 'System'} · {item.order_id || 'Catalogue'} · {item.created_at}</small>
          </li>)}</ul> : <p>No order actions recorded.</p>}
        </div>
      </div>
    </section>
  </div>;
}
