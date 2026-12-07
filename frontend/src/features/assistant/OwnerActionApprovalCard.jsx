import { useState } from 'react';
import './owner-action-approval.css';

const ACTIONS = {
  ship: { title: 'Mark order shipped', confirm: 'Confirm local shipment' },
  price_change: { title: 'Change product price', confirm: 'Confirm price change' },
  refund: { title: 'Record an order refund', confirm: 'Confirm local refund' },
};

function price(cents) {
  if (!Number.isSafeInteger(cents) || cents < 0) return 'Unavailable';
  return `PKR ${(cents / 100).toLocaleString('en-PK', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function outcome(approval) {
  const result = approval.result || {};
  if (approval.status === 'completed') {
    if (approval.message) return approval.message;
    if (approval.action_type === 'ship') return 'Order marked shipped in the local ledger. No courier was booked.';
    if (approval.action_type === 'price_change') return 'New price saved. Existing orders retain their original prices.';
    if (approval.action_type === 'refund') return result.manual_provider_action_required
      ? 'Local refund record completed. Process the actual payment reversal manually with the provider.'
      : 'Local refund record completed. Check the payment method before confirming money was returned.';
    return 'Action completed.';
  }
  if (approval.status === 'rejected') return approval.message || 'Owner rejected this action. Nothing was changed.';
  if (approval.status === 'processing') return 'Decision is processing. Refresh its status before taking further action.';
  if (approval.status === 'failed') return approval.message || 'Action could not be completed. Check the order or product before proposing a new action.';
  return '';
}

export default function OwnerActionApprovalCard({ approval, busy, onDecide }) {
  const [reason, setReason] = useState('');
  const action = ACTIONS[approval.action_type];
  const changes = approval.proposed_changes || {};
  const pending = approval.status === 'pending';
  const canApprove = pending && Boolean(approval.executable);
  const canReject = pending && Boolean(approval.rejectable);
  const canRetry = approval.status === 'processing' && Boolean(approval.retryable);
  const refund = approval.action_type === 'refund';
  const target = changes.order_id || changes.product_id || approval.target;

  return (
    <section id={`owner-action-${approval.id}`} className="owner-action" aria-label={`Owner action approval: ${action?.title || 'proposed action'}`}>
      <div className="owner-action__heading">
        <span className="owner-action__badge">Business action · {approval.status}</span>
        <h3>{action?.title || 'Proposed business action'}</h3>
      </div>
      <p className="owner-action__help">This decision changes saved business data. Approving an agent's answer does not approve this action.</p>
      <dl className="owner-action__details">
        <div><dt>{approval.action_type === 'price_change' ? 'Product ID' : 'Order ID'}</dt><dd>{target || 'Unspecified'}</dd></div>
        {changes.expected_status && <div><dt>Expected order status</dt><dd>{changes.expected_status}</dd></div>}
        {changes.expected_payment_status && <div><dt>Expected payment status</dt><dd>{changes.expected_payment_status}</dd></div>}
        {changes.expected_payment_method && <div><dt>Payment method</dt><dd>{changes.expected_payment_method}</dd></div>}
        {Number.isSafeInteger(changes.expected_total_cents) && <div><dt>Order total</dt><dd>{price(changes.expected_total_cents)}</dd></div>}
        {approval.action_type === 'price_change' && <>
          <div><dt>Current price at proposal</dt><dd>{price(changes.expected_price_cents)}</dd></div>
          <div><dt>Proposed price</dt><dd>{price(changes.new_price_cents)}</dd></div>
        </>}
      </dl>
      {approval.action_type === 'ship' && <p className="owner-action__caution">Shipment confirmation changes the order locally. It does not book a courier or create a tracking number.</p>}
      {refund && <p className="owner-action__caution">This updates the local refund ledger only. A Safepay or other payment provider refund must be processed separately.</p>}
      {canApprove && refund && (
        <label className="owner-action__reason" htmlFor={`refund-reason-${approval.id}`}>
          Your reason for this refund
          <textarea id={`refund-reason-${approval.id}`} rows="2" maxLength="500" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Explain why this refund should be issued" disabled={busy} />
        </label>
      )}
      {pending && !approval.executable && <p className="owner-action__outcome">{approval.message || 'This demo or incomplete proposal cannot change real orders or products.'}</p>}
      {outcome(approval) && <p className="owner-action__outcome" role="status">{outcome(approval)}</p>}
      {approval.status === 'failed' && approval.result?.error && <p className="owner-action__error" role="alert">{approval.result.error}</p>}
      {(canApprove || canReject || canRetry) && <div className="owner-action__actions">
        {canApprove && <button className="button button--primary" type="button" disabled={busy || (refund && !reason.trim())} onClick={() => onDecide(approval.id, 'approve', refund ? reason.trim() : undefined)}>{action?.confirm || 'Confirm action'}</button>}
        {canReject && <button className="button button--quiet" type="button" disabled={busy} onClick={() => onDecide(approval.id, 'reject')}>Reject action</button>}
        {canRetry && <button className="button button--secondary" type="button" disabled={busy} onClick={() => onDecide(approval.id, 'approve', refund ? approval.decision_reason : undefined)}>Resume saved decision</button>}
      </div>}
    </section>
  );
}
