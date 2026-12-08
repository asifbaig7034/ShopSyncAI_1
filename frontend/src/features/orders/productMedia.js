import { uploadProductMedia } from '../../api/client.js';

const mediaTypes = {
  image: { allowed: ['image/jpeg', 'image/png', 'image/webp'], maxBytes: 5 * 1024 * 1024, label: 'Picture (JPG, PNG or WebP, up to 5 MB)' },
  video: { allowed: ['video/mp4', 'video/webm'], maxBytes: 25 * 1024 * 1024, label: 'Video (MP4 or WebM, up to 25 MB)' },
};

export function productMediaLabel(kind) { return mediaTypes[kind]?.label || 'Media'; }

export function validateProductMedia(file, kind) {
  if (!file) return '';
  const rule = mediaTypes[kind];
  if (!rule || !rule.allowed.includes(file.type.toLowerCase())) return `Choose a supported ${kind} file. ${rule?.label || ''}`;
  if (file.size <= 0 || file.size > rule.maxBytes) return `${rule.label}. The selected file is empty or too large.`;
  return '';
}

export async function uploadSelectedMedia(token, productId, files) {
  const failed = {};
  const errors = [];
  for (const kind of ['image', 'video']) {
    if (!files[kind]) continue;
    try { await uploadProductMedia(token, productId, kind, files[kind]); }
    catch (cause) {
      failed[kind] = files[kind];
      errors.push(`${kind}: ${cause.message}`);
    }
  }
  return { failed, errors };
}
