import { useRef, useState } from 'react';
import { productMediaUrl } from '../../api/client.js';
import { productMediaLabel, uploadSelectedMedia, validateProductMedia } from './productMedia.js';

export default function ProductMediaEditor({ token, product, disabled, onUpdated }) {
  const [image, setImage] = useState(null);
  const [video, setVideo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const imageInput = useRef(null);
  const videoInput = useRef(null);
  const sending = useRef(false);
  const imageUrl = productMediaUrl(product.image_url);
  const videoUrl = productMediaUrl(product.video_url);

  function selectFile(event, kind) {
    const file = event.target.files?.[0] || null;
    const invalid = validateProductMedia(file, kind);
    setError(invalid);
    if (invalid) {
      event.target.value = '';
      if (kind === 'image') setImage(null);
      else setVideo(null);
      return;
    }
    if (kind === 'image') setImage(file);
    else setVideo(file);
  }

  async function submit(event) {
    event.preventDefault();
    if (sending.current || disabled || (!image && !video)) return;
    sending.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { failed, errors } = await uploadSelectedMedia(token, product.id, { image, video });
      setImage(failed.image || null);
      setVideo(failed.video || null);
      if (!failed.image && imageInput.current) imageInput.current.value = '';
      if (!failed.video && videoInput.current) videoInput.current.value = '';
      if (errors.length) setError(`Product ${product.id} is still saved. ${errors.join(' · ')}. Try the upload again here.`);
      else setNotice(`Media saved for product ${product.id}.`);
      try { await onUpdated(); }
      catch (cause) { setError(`Media uploaded, but product list could not refresh: ${cause.message}`); }
    } finally { sending.current = false; setBusy(false); }
  }

  return <div className="product-media-editor">
    {(imageUrl || videoUrl) && <div className="product-media-editor__previews">
      {imageUrl && <img src={imageUrl} alt={`${product.name} picture`} loading="lazy" />}
      {videoUrl && <video controls preload="none" poster={imageUrl || undefined} aria-label={`${product.name} video`} src={videoUrl} />}
    </div>}
    <form className="product-media-editor__form" onSubmit={submit}>
      <label>{imageUrl ? 'Replace picture' : 'Add picture'}
        <input ref={imageInput} type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => selectFile(event, 'image')} disabled={busy || disabled} />
      </label>
      <label>{videoUrl ? 'Replace video' : 'Add video'}
        <input ref={videoInput} type="file" accept="video/mp4,video/webm" onChange={(event) => selectFile(event, 'video')} disabled={busy || disabled} />
      </label>
      <small>{productMediaLabel('image')} · {productMediaLabel('video')}</small>
      <button className="button button--secondary" type="submit" disabled={busy || disabled || (!image && !video)}>{busy ? 'Uploading…' : 'Upload media'}</button>
    </form>
    {error && <p className="feature-error" role="alert">{error}</p>}
    {notice && <p className="feature-success" role="status">{notice}</p>}
  </div>;
}
