import Brand from '../../components/Brand.jsx';
import { useEffect, useState } from 'react';
import { staffAccount } from './staffClient.js';

export default function StaffPortal() {
  const [session, setSession] = useState(null);
  const [mode, setMode] = useState('login');
  const [email, setEmail] = useState('');
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const [inviteCode, setInviteCode] = useState('');
  const [resetCode, setResetCode] = useState('');
  const [products, setProducts] = useState([]);
  const [orders, setOrders] = useState([]);
  const [quantities, setQuantities] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function refresh(access = session) {
    if (!access) return;
    const perms = access.staff.permissions || [];
    const [productResult, orderResult] = await Promise.all([
      perms.includes('inventory') ? staffAccount.products(access.access_token) : Promise.resolve({ items: [] }),
      perms.includes('orders') ? staffAccount.orders(access.access_token) : Promise.resolve({ items: [] }),
    ]);
    setProducts(productResult.items || []);
    setOrders(orderResult.items || []);
  }

  useEffect(() => {
    if (!session) return;
    let active = true;
    const perms = session.staff.permissions || [];
    Promise.all([
      perms.includes('inventory') ? staffAccount.products(session.access_token) : Promise.resolve({ items: [] }),
      perms.includes('orders') ? staffAccount.orders(session.access_token) : Promise.resolve({ items: [] }),
    ]).then(([productResult, orderResult]) => {
      if (active) { setProducts(productResult.items || []); setOrders(orderResult.items || []); }
    }).catch((err) => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [session]);

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (mode === 'forgot') {
        await staffAccount.requestReset(email.trim());
        setMode('reset');
        setNotice('If this email has a staff account, check its inbox for a recovery code.');
      } else if (mode === 'reset') {
        await staffAccount.confirmReset(email.trim(), resetCode.trim(), password);
        setPassword('');
        setResetCode('');
        setMode('login');
        setNotice('Password changed. Log in with the new password.');
      } else {
        const result = mode === 'signup'
          ? await staffAccount.signup({ invite_code: inviteCode.trim(), name: name.trim(), email: email.trim(), password })
          : await staffAccount.login(email.trim(), password);
        setPassword('');
        setInviteCode('');
        setSession(result);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    if (!session) return;
    try { await staffAccount.logout(session.access_token); } catch { /* Always discard the browser session. */ }
    setSession(null);
    setProducts([]);
    setOrders([]);
    setNotice('Signed out.');
  }

  async function perform(action, success, afterSave) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await action();
      afterSave?.();
      setNotice(success);
      try { await refresh(); }
      catch (err) { setError(`Saved, but the list could not refresh: ${err.message}`); }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <div className={`app-shell staff-shell ${session ? 'staff-shell--active' : 'staff-shell--login'}`}>
    <a className="skip-link" href="#staff-content">Skip to main content</a>
    <header className="site-header"><Brand /><div className="site-header__links"><a href="/welcome">About ShopSync</a><a href="/owner">Owner sign in</a><span className="header-context">Staff workspace</span></div></header>
    <main className="workspace" id="staff-content">
      <section className="intro"><div className="eyebrow">LIMITED STAFF ACCESS</div><h1>{session ? `Welcome, ${session.staff.name}.` : 'Staff sign in'}</h1><p>Inventory and shipment tasks assigned by the business owner. Owner settings, approvals and integrations remain private.</p></section>
      {error && <p className="feature-error" role="alert">{error}</p>}
      {notice && <p className="feature-success" role="status">{notice}</p>}
      {session ? <div className="staff-workspace">
        <div className="feature-tools"><p>Signed in as {session.staff.email}. Access is limited to {(session.staff.permissions || []).join(' and ')}.</p><button className="button button--secondary" type="button" onClick={logout} disabled={busy}>Log out</button></div>
        {(session.staff.permissions || []).includes('inventory') && <section className="feature-section"><h3>Inventory restock</h3><div className="feature-list">{products.map((product) => <form className="feature-list-item" key={product.id} onSubmit={(event) => {
          event.preventDefault();
          const quantity = Number(quantities[product.id]);
          if (!Number.isSafeInteger(quantity) || quantity < 1) return;
          perform(() => staffAccount.restock(session.access_token, product.id, quantity), 'Stock updated.', () => setQuantities((previous) => ({ ...previous, [product.id]: '' })));
        }}><strong>{product.name} ({product.sku})</strong><span>Available: {product.stock_qty}</span><label htmlFor={`staff-restock-${product.id}`}>Add quantity</label><input id={`staff-restock-${product.id}`} type="number" min="1" step="1" required value={quantities[product.id] || ''} onChange={(event) => setQuantities({ ...quantities, [product.id]: event.target.value })} disabled={busy} /><button className="button button--primary" type="submit" disabled={busy}>Add stock</button></form>)}{products.length === 0 && <p className="feature-empty">No products yet.</p>}</div></section>}
        {(session.staff.permissions || []).includes('orders') && <section className="feature-section"><h3>Shipment status</h3><div className="feature-list">{orders.map((order) => <div className="feature-list-item" key={order.id}><strong>Order {order.id}</strong><span>Status: {order.status}</span>{order.status === 'CONFIRMED' && <button className="button button--primary" type="button" disabled={busy} onClick={() => perform(() => staffAccount.ship(session.access_token, order.id), 'Order marked shipped.')}>Mark shipped</button>}</div>)}{orders.length === 0 && <p className="feature-empty">No orders yet.</p>}</div></section>}
      </div> : <section className="side-panel auth-panel" aria-label="Staff account">
        <div className="auth-tabs"><button className="button button--quiet" type="button" onClick={() => { setMode('login'); setPassword(''); setError(''); }} disabled={busy}>Log in</button><button className="button button--quiet" type="button" onClick={() => { setMode('signup'); setPassword(''); setError(''); }} disabled={busy}>Use invitation</button><button className="button button--quiet" type="button" onClick={() => { setMode('forgot'); setPassword(''); setError(''); }} disabled={busy}>Forgot password?</button></div>
        <form className="auth-form" onSubmit={submit}>
          {mode === 'signup' && <><label htmlFor="staff-invite-code">Private invitation code</label><input id="staff-invite-code" required autoComplete="off" value={inviteCode} onChange={(event) => setInviteCode(event.target.value)} disabled={busy} /><label htmlFor="staff-name">Your name</label><input id="staff-name" required minLength="2" maxLength="80" autoComplete="name" value={name} onChange={(event) => setName(event.target.value)} disabled={busy} /></>}
          <label htmlFor="staff-email">Staff email</label><input id="staff-email" type="email" required maxLength="254" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} disabled={busy || mode === 'reset'} />
          {mode === 'reset' && <><label htmlFor="staff-reset-code">Recovery code</label><input id="staff-reset-code" required minLength="32" maxLength="128" autoComplete="one-time-code" value={resetCode} onChange={(event) => setResetCode(event.target.value)} disabled={busy} /></>}
          {mode !== 'forgot' && <><label htmlFor="staff-password">{mode === 'reset' ? 'New password' : 'Password'}</label><input id="staff-password" type="password" minLength={mode === 'login' ? undefined : 12} required autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy} /></>}
          <button className="button button--primary" type="submit" disabled={busy}>{busy ? 'Please wait…' : mode === 'signup' ? 'Create staff account' : mode === 'forgot' ? 'Email recovery code' : mode === 'reset' ? 'Reset password' : 'Log in'}</button>
        </form>
        <p className="settings-help"><a href="/owner">Owner sign in</a> · <a href="/">Customer shop</a></p>
      </section>}
    </main>
  </div>;
}
