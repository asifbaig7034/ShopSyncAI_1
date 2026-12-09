import { useEffect, useState } from 'react';
import { staffAdmin } from './staffClient.js';

export default function StaffManagement({ token }) {
  const [members, setMembers] = useState([]);
  const [email, setEmail] = useState('');
  const [permissions, setPermissions] = useState(['inventory']);
  const [invitation, setInvitation] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  function refresh() {
    return staffAdmin.list(token).then((result) => setMembers(result.items || []));
  }

  useEffect(() => {
    let active = true;
    staffAdmin.list(token).then((result) => { if (active) setMembers(result.items || []); })
      .catch((err) => { if (active) setError(err.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [token]);

  async function invite(event) {
    event.preventDefault();
    if (busy || permissions.length === 0) return;
    setError('');
    setInvitation(null);
    setBusy(true);
    try {
      const result = await staffAdmin.invite(token, email.trim(), permissions);
      setInvitation(result);
      setEmail('');
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function deactivate(member) {
    if (busy || !window.confirm(`Remove staff access for ${member.email}?`)) return;
    setError('');
    setInvitation(null);
    setBusy(true);
    try {
      await staffAdmin.deactivate(token, member.id);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <section data-setting-group="team" id="staff-access" className="settings-section settings-fields" aria-label="Limited staff access">
    <h3>Staff access</h3>
    <p className="settings-help">Invite a staff member by email for limited stock or shipment updates. Staff cannot enter the owner dashboard, approve refunds, or manage integrations. Give the invitation code to that person privately; it appears here only once.</p>
    {error && <p className="settings-message settings-message--error" role="alert">{error}</p>}
    <button className="button button--quiet" type="button" disabled={busy} onClick={async () => { setBusy(true); setError(''); try { await refresh(); } catch (cause) { setError(cause.message); } finally { setBusy(false); } }}>Refresh staff</button>
    <form className="settings-channel-form" onSubmit={invite}>
      <label htmlFor="staff-invite-email">Staff email</label>
      <input id="staff-invite-email" type="email" required maxLength="254" value={email} onChange={(event) => setEmail(event.target.value)} disabled={busy} />
      <label className="settings-agent"><span><strong>Inventory restock</strong><small>View product stock and add stock.</small></span><input type="checkbox" checked={permissions.includes('inventory')} onChange={(event) => setPermissions(event.target.checked ? [...permissions, 'inventory'] : permissions.filter((p) => p !== 'inventory'))} disabled={busy} /></label>
      <label className="settings-agent"><span><strong>Mark orders shipped</strong><small>View limited order status and mark confirmed orders shipped.</small></span><input type="checkbox" checked={permissions.includes('orders')} onChange={(event) => setPermissions(event.target.checked ? [...permissions, 'orders'] : permissions.filter((p) => p !== 'orders'))} disabled={busy} /></label>
      <button className="button button--primary" type="submit" disabled={busy || !permissions.length}>Create invitation</button>
    </form>
    {invitation?.invite_code && <p className="settings-message settings-message--success" role="status">Invitation code (shown only now): <code className="staff-code">{invitation.invite_code}</code> Share it privately with {invitation.email || 'the invited staff member'}. They can sign up at <a href="/staff">Staff sign in</a>.</p>}
    {loading ? <p className="settings-help">Loading staff…</p> : <ul className="staff-list">{members.map((member) => <li key={member.id}><strong>{member.name || member.email}</strong><span>{member.email} · {member.status || 'active'} · {(member.permissions || []).join(', ')}</span>{member.status !== 'inactive' && member.active !== false && <button className="button button--quiet" type="button" disabled={busy} onClick={() => deactivate(member)}>Remove access</button>}</li>)}{members.length === 0 && <li>No staff members yet.</li>}</ul>}
  </section>;
}
