import { useRef, useState } from 'react';
import { createOrderDraft } from '../../api/client.js';

export default function ManualOrderForm({ token, products, disabled, sandboxEnabled, safepayReady, onCreated }) {
  const [fields, setFields] = useState({ name: '', phone: '', delivery_address: '', payment_method: 'COD' });
  const [items, setItems] = useState([{ product_id: '', quantity: 1 }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [uncertain, setUncertain] = useState(false);
  const attempt = useRef(null);
  const locked = disabled || busy || uncertain;

  async function submit(event) {
    event.preventDefault();
    if (busy || disabled) return;
    setError('');
    if (!attempt.current) {
      attempt.current = { ...fields, items: items.map((item) => ({ ...item, quantity: Number(item.quantity) })), source_key: crypto.randomUUID() };
    }
    setBusy(true);
    try {
      const order = await createOrderDraft(token, attempt.current);
      attempt.current = null;
      setUncertain(false);
      setFields({ name: '', phone: '', delivery_address: '', payment_method: 'COD' });
      setItems([{ product_id: '', quantity: 1 }]);
      await onCreated(order);
    } catch (cause) {
      // A missing HTTP receipt can mean the draft was saved. Keep its exact
      // request/key and freeze edits until the retry resolves that outcome.
      const unknown = !cause.status || cause.status >= 500;
      setUncertain(unknown);
      if (!unknown) attempt.current = null;
      setError(cause.message);
    } finally { setBusy(false); }
  }

  return <form className="feature-form" aria-label="Create manual order" onSubmit={submit}>
    <h3>Create manual order</h3>
    <p>Save a draft, review its details, then confirm it in the order list.</p>
    {error && <p className="feature-error" role="alert">{error}{uncertain && ' Retry the saved request to recover its outcome.'}</p>}
    <label>Customer name<input value={fields.name} required maxLength={100} disabled={locked} onChange={(event) => setFields({ ...fields, name: event.target.value })} /></label>
    <label>Customer phone<input type="tel" value={fields.phone} required pattern="\+?[0-9]{8,15}" placeholder="923001234567" disabled={locked} onChange={(event) => setFields({ ...fields, phone: event.target.value })} /></label>
    {items.map((item, index) => <div className="feature-row" key={index}>
      <label>Order product {index + 1}<select required value={item.product_id} disabled={locked} onChange={(event) => setItems(items.map((row, i) => i === index ? { ...row, product_id: event.target.value } : row))}><option value="">Choose product</option>{products.filter((product) => product.id === item.product_id || !items.some((row) => row.product_id === product.id)).map((product) => <option key={product.id} value={product.id}>{product.name} · PKR {(product.price_cents / 100).toFixed(2)} · {product.stock_qty} in stock</option>)}</select></label>
      <label>Order quantity {index + 1}<input type="number" min="1" max="100" step="1" required value={item.quantity} disabled={locked} onChange={(event) => setItems(items.map((row, i) => i === index ? { ...row, quantity: event.target.value } : row))} /></label>
      {items.length > 1 && <button type="button" className="button button--quiet" disabled={locked} onClick={() => setItems(items.filter((_, i) => i !== index))}>Remove item {index + 1}</button>}
    </div>)}
    <button type="button" className="button button--quiet" disabled={locked || items.length >= Math.min(products.length, 25)} onClick={() => setItems([...items, { product_id: '', quantity: 1 }])}>Add another item</button>
    <label>Order delivery address<textarea required maxLength={500} value={fields.delivery_address} disabled={locked} onChange={(event) => setFields({ ...fields, delivery_address: event.target.value })} /></label>
    <label>Order payment method<select value={fields.payment_method} disabled={locked} onChange={(event) => setFields({ ...fields, payment_method: event.target.value })}><option value="COD">Cash on delivery</option><option value="BANK_TRANSFER">Bank transfer</option>{sandboxEnabled && <option value="SANDBOX_CARD">Local test card</option>}{safepayReady && <option value="SAFEPAY_SANDBOX">Safepay test checkout</option>}</select></label>
    <button type="submit" className="button button--primary" disabled={busy || disabled || !products.length}>{busy ? 'Saving…' : uncertain ? 'Retry saved draft' : 'Create order draft'}</button>
  </form>;
}
