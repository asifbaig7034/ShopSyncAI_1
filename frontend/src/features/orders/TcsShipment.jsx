import { useEffect, useState } from 'react';
import { bookTcsOrder, cancelTcsOrder, getTcsStatus, reconcileTcsOrder, resolveTcsCancellation, trackTcsOrder } from '../../api/client.js';

export default function TcsShipment({ token, order, onUpdated }) {
  const [setup, setSetup] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [tracking, setTracking] = useState(null);
  const [form, setForm] = useState({ destination_city: '', email: '', weight: 1, pieces: 1 });
  useEffect(() => { let active = true; getTcsStatus(token).then(value => { if (active) setSetup(value); }).catch(() => { if (active) setSetup({ ready: false, missing: ['Unable to check server setup'] }); }); return () => { active = false; }; }, [token]);
  const shipment = order.courier_shipment;
  async function act(operation) {
    setBusy(true); setError('');
    try { await operation(); await onUpdated(); }
    catch (e) { setError(e.message); await onUpdated(); }
    finally { setBusy(false); }
  }
  if (order.payment_method !== 'COD' && !shipment) return null;
  return <section aria-label={`TCS shipment ${order.id}`}>
    <strong>TCS courier</strong>
    {error && <p role="alert">{error}</p>}
    {shipment ? <>
      <p>{shipment.status} {shipment.consignment && <>? CN {shipment.consignment}</>}</p>
      {['BOOKING', 'CANCELLING', 'UNCERTAIN'].includes(shipment.status) && <p>Check reference {order.id} in your TCS merchant portal. Do not book again while the outcome is unresolved.</p>}
      <button type="button" disabled={busy || !setup?.ready} onClick={() => act(async () => setTracking(await trackTcsOrder(token, order.id)))}>Track TCS reference</button>
      {shipment.status === 'BOOKED' && order.status === 'CONFIRMED' && <button type="button" disabled={busy} onClick={() => { if (window.confirm('Cancel this shipment with TCS? The order remains active until you cancel it separately.')) act(() => cancelTcsOrder(token, order.id)); }}>Cancel TCS shipment</button>}
      {['BOOKING', 'UNCERTAIN'].includes(shipment.status) && !shipment.consignment && <button type="button" disabled={busy || !setup?.ready} onClick={() => act(() => reconcileTcsOrder(token, order.id))}>Recover booking from TCS reference</button>}
      {['UNCERTAIN', 'CANCELLING'].includes(shipment.status) && shipment.consignment && <button type="button" disabled={busy} onClick={() => {
        const outcome = window.prompt('After checking the TCS merchant portal, enter active or cancelled:');
        if (!outcome) return;
        if (!['active', 'cancelled'].includes(outcome)) { setError('Enter active or cancelled after verifying the portal.'); return; }
        const evidence = window.prompt('Record the portal verification or TCS support reference (at least 10 characters):');
        if (!evidence) return;
        act(() => resolveTcsCancellation(token, order.id, { outcome, evidence }));
      }}>Resolve cancellation after TCS portal check</button>}
      {tracking && <p role="status">{tracking.shipments.length ? tracking.shipments.map(s => `${s.consignmentNumber || 'CN pending'}: ${s.origin || ''} ? ${s.destination || ''} ${s.remarks || ''}`).join('; ') : 'No shipment details returned. Check the merchant portal.'}</p>}
    </> : order.status === 'CONFIRMED' && <>
      {!setup?.ready && <p role="status">TCS setup: {setup ? setup.missing.join(', ') : 'checking server configuration'}</p>}
      <form onSubmit={event => { event.preventDefault(); if (window.confirm('Create a real production TCS COD shipment for this order?')) act(() => bookTcsOrder(token, order.id, { ...form, weight: Number(form.weight), pieces: Number(form.pieces) })); }}>
        <label>Destination city<input required maxLength={80} value={form.destination_city} onChange={e => setForm({ ...form, destination_city: e.target.value })} /></label>
        <label>Consignee email<input required type="email" maxLength={254} value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} /></label>
        <label>Weight (kg)<input required type="number" min="0.01" max="100" step="0.01" value={form.weight} onChange={e => setForm({ ...form, weight: e.target.value })} /></label>
        <label>Pieces<input required type="number" min="1" max="100" step="1" value={form.pieces} onChange={e => setForm({ ...form, pieces: e.target.value })} /></label>
        <button type="submit" disabled={busy || !setup?.ready}>Book TCS COD shipment</button>
      </form>
    </>}
  </section>;
}
