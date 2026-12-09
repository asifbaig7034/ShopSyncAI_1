export default function Brand({ href = '/welcome', light = false }) {
  return <a className={`sync-brand${light ? ' sync-brand--light' : ''}`} href={href} aria-label="ShopSync AI home">
    <span className="sync-brand__symbol" aria-hidden="true"><svg viewBox="0 0 32 32" fill="none"><path d="M23 8H12a5 5 0 0 0 0 10h8a3 3 0 0 1 0 6H8 M9 24h11a5 5 0 0 0 0-10h-8a3 3 0 0 1 0-6h12" stroke="currentColor" strokeWidth="2.7" strokeLinecap="round" /></svg></span>
    <span>ShopSync<span className="sync-brand__ai">AI</span></span>
  </a>;
}
