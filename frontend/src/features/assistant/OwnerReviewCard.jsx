import { useEffect, useState } from 'react';
import './owner-review.css';
import { AGENT_DISPLAY_NAMES } from './agentDisplayName.js';

export default function OwnerReviewCard({ review, busy, onDecide }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(review.draft || '');

  useEffect(() => {
    setDraft(review.draft || '');
    setEditing(false);
  }, [review.agent_code, review.draft]);

  const name = AGENT_DISPLAY_NAMES[review.agent_code] || review.agent_label || 'Agent';
  return (
    <section className="owner-review" aria-label={`Review ${name} result`}>
      <div className="owner-review__heading">
        <span className="owner-review__badge">Owner review needed</span>
        <h3>{name}</h3>
      </div>
      <p className="owner-review__help">This agent's proposed answer is paused. Approve it, edit its wording, or reject it to continue.</p>
      {review.request && <p className="owner-review__request">Your request: {review.request}</p>}
      {editing ? (
        <label className="owner-review__edit-label" htmlFor="owner-review-draft">
          Edited answer
          <textarea id="owner-review-draft" rows="5" maxLength="5000" value={draft} onChange={(event) => setDraft(event.target.value)} disabled={busy} />
        </label>
      ) : <div className="owner-review__draft" dir="auto">{review.draft || 'The agent returned no text.'}</div>}
      <div className="owner-review__actions">
        {editing ? (
          <>
            <button className="button button--primary" type="button" disabled={busy || !draft.trim() || draft.trim() === (review.draft || '').trim()} onClick={() => onDecide('edit', draft.trim())}>Save edit & continue</button>
            <button className="button button--quiet" type="button" disabled={busy} onClick={() => setEditing(false)}>Cancel edit</button>
          </>
        ) : (
          <>
            <button className="button button--primary" type="button" disabled={busy} onClick={() => onDecide('approve')}>Approve & continue</button>
            <button className="button button--secondary" type="button" disabled={busy} onClick={() => setEditing(true)}>Edit answer</button>
            <button className="button button--quiet" type="button" disabled={busy} onClick={() => onDecide('reject')}>Reject result</button>
          </>
        )}
      </div>
    </section>
  );
}
