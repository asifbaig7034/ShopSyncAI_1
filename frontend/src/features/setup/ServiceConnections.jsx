import { useEffect, useState } from 'react';
const base = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const names = { facebook: 'Facebook', instagram: 'Instagram', courier: 'Courier', payment: 'Payment' };

export default function ServiceConnections({ token, onChanged }) {
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [credentials, setCredentials] = useState({});
  async function request(path = '', method = 'GET', body) {
    const response = await fetch(base + '/api/setup/connections' + path, { method, headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}) });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Connection could not be saved. Check the fields.');
    return data;
  }
  useEffect(() => { let active = true; request().then((data) => { if (active) setItems(data.items); }).catch((cause) => { if (active) setError(cause.message); }); return () => { active = false; }; }, [token]);
  async function change(provider, disconnect = false) {
    if (busy) return;
    setBusy(provider); setError('');
    try {
      const result = await request('/' + provider, disconnect ? 'DELETE' : 'POST', disconnect ? null : { mode: 'sandbox', ...credentials[provider] });
      setItems((current) => current.map((item) => item.provider === provider ? result : item));
      onChanged?.();
      setCredentials((current) => ({ ...current, [provider]: { mode: current[provider]?.mode || 'sandbox', page_id: '', access_token: '' } }));
    } catch (cause) { setError(cause.message); }
    finally { setBusy(''); }
  }
  return <section data-setting-group="connections" className="settings-section settings-fields" aria-label="Business service connections">
    <h3>Business service connections</h3>
    <button type="button" className="button button--secondary" disabled={!!busy} onClick={async () => { setBusy('meta'); setError(''); try { const result = await request('/meta/discover', 'POST', {}); const updated = await request(); setItems(updated.items); setError(result.connected.length ? '' : result.message); onChanged?.(); } catch (cause) { setError(cause.message); } finally { setBusy(''); } }}>Connect Meta accounts using saved server key</button>
    <p className="settings-help">Local sandboxes let you finish setup without provider credentials. Facebook and Instagram can also verify real account read access. WhatsApp and Safepay have their own connection controls below.</p>
    {error && <p className="feature-error" role="alert">{error}</p>}
    {items.map((item) => { const fields = credentials[item.provider] || { mode: 'sandbox', page_id: '', access_token: '' }; return <form key={item.provider} className="settings-channel-form" aria-label={names[item.provider] + ' connection'} onSubmit={(event) => { event.preventDefault(); change(item.provider); }}>
      <h4>{names[item.provider]}</h4><p role="status">{item.status === 'not_connected' ? 'Not connected' : item.status === 'connected_sandbox' ? 'Connected to local sandbox' : 'Account read access verified'}{item.display_name && ` · ${item.display_name}`}</p>
      {['facebook', 'instagram'].includes(item.provider) && <><label>Connection mode<select value={fields.mode} disabled={!!busy} onChange={(event) => setCredentials({ ...credentials, [item.provider]: { ...fields, mode: event.target.value } })}><option value="sandbox">Local sandbox</option><option value="live">Verify real account read access</option></select></label>{fields.mode === 'live' && <><label>Facebook Page ID<input required pattern="[0-9]{5,25}" maxLength={25} value={fields.page_id} disabled={!!busy} onChange={(event) => setCredentials({ ...credentials, [item.provider]: { ...fields, page_id: event.target.value } })} /></label><label>Page access token<input type="password" autoComplete="off" required minLength={20} maxLength={4096} value={fields.access_token} disabled={!!busy} onChange={(event) => setCredentials({ ...credentials, [item.provider]: { ...fields, access_token: event.target.value } })} /></label></>}</>}
      <button type="submit" className="button button--secondary" disabled={!!busy}>{busy === item.provider ? 'Saving…' : 'Connect ' + names[item.provider]}</button>{item.status !== 'not_connected' && <button type="button" className="button button--quiet" disabled={!!busy} onClick={() => change(item.provider, true)}>Disconnect {names[item.provider]}</button>}
    </form>; })}
  </section>;
}
