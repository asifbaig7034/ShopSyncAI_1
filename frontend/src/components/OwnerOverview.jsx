import UiIcon from './UiIcon.jsx';
const modules = [
  ['assistant', 'Your business, in conversation', 'Ask about stock, review orders, or find a customer request.', 'Open owner chat'],
  ['products', 'A catalogue that stays organised', 'Manage your products, photos, prices and available stock.', 'Manage products'],
  ['inbox', 'Every conversation, together', 'Read customer questions and take over when a person is needed.', 'Open customer inbox'],
  ['orders', 'From request to fulfilment', 'Review order details, approvals, payments and shipments.', 'Manage orders'],
];
export default function OwnerOverview({ name, orderCount, riskCount, attentionCount, onNavigate }) {
  return <div className="owner-overview">
    <div className="overview-welcome"><div><span className="eyebrow">YOUR DAILY WORKSPACE</span><h2>A clear view of your business.</h2><p>Welcome back, {name}. Pick up where your business needs you.</p></div><span className="overview-mark"><UiIcon name="shop" size={42} /></span></div>
    <div className="metric-grid">
      {[['Saved orders', orderCount, 'orders', 'View orders'], ['Awaiting risk approval', riskCount, 'orders', 'Review orders'], ['WhatsApp attention', attentionCount, 'inbox', 'Open inbox']].map(([label,value,destination,action]) => <button className="metric-card" key={label} onClick={() => onNavigate(destination)}><span>{label}<UiIcon name={destination} /></span><strong>{value ?? '—'}</strong><small>{action}<UiIcon name="arrow" size={16} /></small></button>)}
    </div>
    <div className="section-heading"><div><span className="eyebrow">MADE FOR YOUR WORKDAY</span><h3>Everything has its place.</h3></div><span className="muted">Choose a workspace to get started</span></div>
    <div className="module-grid">{modules.map(([id,title,description,action]) => <button key={id} className="module-card" onClick={() => onNavigate(id)}><span className="module-icon"><UiIcon name={id} size={24} /></span><h3>{title}</h3><p>{description}</p><span className="module-card__action">{action}<UiIcon name="arrow" size={18} /></span></button>)}</div>
    <div className="overview-bottom"><UiIcon name="shield" /><div><strong>Your decisions stay yours.</strong><p>Manage agent access, team permissions and connected channels in settings.</p></div><button className="button button--secondary" onClick={() => onNavigate('settings')}>Open settings</button></div>
  </div>;
}
