import { useEffect, useRef, useState } from 'react';
import {
  deleteStorefrontProductReview, getStorefrontProductReviews, submitStorefrontProductReview,
} from '../../api/client.js';

function stars(value) {
  const filled = Math.min(5, Math.max(0, Math.round(Number(value) || 0)));
  return `${'★'.repeat(filled)}${'☆'.repeat(5 - filled)}`;
}

function reviewDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString();
}

export default function ProductReviews({ product, customerToken, refreshRevision, onSignIn, onReviewSaved }) {
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [rating, setRating] = useState(0);
  const [comment, setComment] = useState('');
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [notice, setNotice] = useState('');
  const active = useRef(true);
  const requestVersion = useRef(0);
  const previousRefresh = useRef(refreshRevision);

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; requestVersion.current += 1; };
  }, []);

  useEffect(() => {
    if (previousRefresh.current === refreshRevision) return;
    previousRefresh.current = refreshRevision;
    if (open) loadReviews();
  }, [refreshRevision]);

  async function loadReviews({ append = false, prefill = false } = {}) {
    const version = ++requestVersion.current;
    setLoading(true);
    setLoadError('');
    try {
      // Distinct displayed reviews can be fewer than rows fetched when another
      // customer updates a review between pages. Advance by server row offset.
      const offset = append ? (details?.next_offset ?? details?.reviews?.length ?? 0) : 0;
      const result = await getStorefrontProductReviews(product.id, customerToken, offset);
      if (active.current && requestVersion.current === version) {
        setDetails((current) => {
          const merged = append && current
            ? [...current.reviews, ...(result.reviews || [])]
            : result.reviews || [];
          const seen = new Set();
          return {
            ...result,
            reviews: merged.filter((review) => {
              if (seen.has(review.id)) return false;
              seen.add(review.id);
              return true;
            }),
            catalog_revision: refreshRevision,
            next_offset: offset + (result.reviews?.length || 0),
            my_review: result.my_review ?? (append ? current?.my_review : null),
          };
        });
        if (prefill && result.my_review) {
          setRating(result.my_review.stars);
          setComment(result.my_review.comment);
        }
      }
    } catch (cause) {
      if (active.current && requestVersion.current === version) setLoadError(cause.message);
    } finally {
      if (active.current && requestVersion.current === version) setLoading(false);
    }
  }

  function toggleReviews() {
    const next = !open;
    setOpen(next);
    // Each reopen fetches current public comments, even if this tab cached an
    // earlier list before another customer posted a review.
    if (next) loadReviews({ prefill: !details });
  }

  async function saveReview(event) {
    event.preventDefault();
    if (!customerToken || saving) return;
    const text = comment.trim();
    setFormError('');
    setNotice('');
    if (!Number.isInteger(rating) || rating < 1 || rating > 5 || !text || text.length > 500) {
      setFormError('Choose 1 to 5 stars and write a comment of up to 500 characters.');
      return;
    }
    setSaving(true);
    try {
      await submitStorefrontProductReview(customerToken, product.id, { stars: rating, comment: text });
      if (!active.current) return;
      setNotice('Review published. Every customer can read your stars and comment.');
      loadReviews({ prefill: true });
      onReviewSaved();
    } catch (cause) {
      if (active.current) setFormError(cause.message);
    } finally {
      if (active.current) setSaving(false);
    }
  }

  async function removeReview() {
    if (!customerToken || !details?.my_review || saving
        || !window.confirm('Delete your public review of this product? Every customer will stop seeing it.')) return;
    setFormError('');
    setNotice('');
    setSaving(true);
    try {
      await deleteStorefrontProductReview(customerToken, product.id);
      if (!active.current) return;
      setDetails(null);
      setRating(0);
      setComment('');
      setNotice('Your public review was removed.');
      loadReviews();
      onReviewSaved();
    } catch (cause) {
      if (active.current) setFormError(cause.message);
    } finally {
      if (active.current) setSaving(false);
    }
  }

  const currentDetails = details?.catalog_revision === refreshRevision ? details : null;
  const count = Number(currentDetails?.review_count ?? product.review_count ?? details?.review_count ?? 0) || 0;
  const average = Number(currentDetails?.average_rating ?? product.average_rating ?? details?.average_rating ?? 0) || 0;
  const reviewItems = Array.isArray(details?.reviews) ? details.reviews : [];

  return <section className="storefront-reviews" aria-label={`Public reviews for ${product.name}`}>
    <div className="storefront-reviews__summary">
      <span className="storefront-reviews__stars" aria-hidden="true">{stars(average)}</span>
      <span>{count ? `${average.toFixed(1)} / 5 · ${count} ${count === 1 ? 'review' : 'reviews'}` : 'No reviews yet'}</span>
    </div>
    <button className="storefront-reviews__toggle" type="button" aria-expanded={open} onClick={toggleReviews}>
      {open ? 'Hide public reviews' : count ? `Read ${count} public ${count === 1 ? 'review' : 'reviews'}` : 'Write the first review'}
    </button>
    {open && <button className="storefront-reviews__more" type="button" disabled={loading} onClick={() => loadReviews()}>{loading ? 'Loading…' : 'Refresh comments'}</button>}
    {open && <div className="storefront-reviews__panel">
      {loading && <p className="storefront-reviews__message" role="status">Loading customer reviews…</p>}
      {loadError && <div className="storefront-reviews__error" role="alert">{loadError} <button type="button" onClick={() => loadReviews({ prefill: !details })}>Retry</button></div>}
      {!loading && !loadError && reviewItems.length === 0 && <p className="storefront-reviews__message">No public comments yet.</p>}
      {reviewItems.length > 0 && <div className="storefront-reviews__list">
        {reviewItems.map((review) => <article className="storefront-reviews__entry" key={review.id}>
          <div><strong>{customerToken && review.id === details?.my_review?.id ? 'Your review' : 'Customer'}</strong><span className="storefront-reviews__stars" role="img" aria-label={`${review.stars} out of 5 stars`}>{stars(review.stars)}</span></div>
          <p dir="auto">{review.comment}</p>
          {review.updated_at || review.created_at ? <time dateTime={review.updated_at || review.created_at}>{reviewDate(review.updated_at || review.created_at)}</time> : null}
        </article>)}
      </div>}
      {details?.has_more && <button className="storefront-reviews__more" type="button" disabled={loading} onClick={() => loadReviews({ append: true })}>{loading ? 'Loading…' : 'Load more public comments'}</button>}
      {customerToken && !loading ? <form className="storefront-reviews__form" onSubmit={saveReview}>
        <span>Your rating</span>
        <div className="storefront-reviews__rating" role="group" aria-label={`Rate ${product.name}`}>
          {[1, 2, 3, 4, 5].map((value) => <button key={value} type="button" aria-label={`${value} ${value === 1 ? 'star' : 'stars'}`} aria-pressed={rating === value} className={value <= rating ? 'is-selected' : ''} disabled={saving} onClick={() => setRating(value)}>★</button>)}
        </div>
        <label htmlFor={`review-comment-${product.id}`}>Public comment</label>
        <textarea id={`review-comment-${product.id}`} rows={3} maxLength={500} value={comment} onChange={(event) => setComment(event.target.value)} disabled={saving} placeholder="What did you think of this product?" required />
        <small>Your stars and comment are visible to everyone. Do not include your phone number, email, or address. Saving again updates your review.</small>
        {formError && <p className="storefront-reviews__error" role="alert">{formError}</p>}
        {notice && <p className="storefront-reviews__success" role="status">{notice}</p>}
        <button type="submit" className="button button--secondary" disabled={saving || rating < 1 || !comment.trim()}>{saving ? 'Publishing…' : 'Publish review'}</button>
        {details?.my_review && <button type="button" className="button button--quiet storefront-reviews__delete" disabled={saving} onClick={removeReview}>Delete my public review</button>}
      </form> : !customerToken && <button type="button" className="button button--quiet" onClick={onSignIn}>Sign in to leave a public review</button>}
    </div>}
  </section>;
}
