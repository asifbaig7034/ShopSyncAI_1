import { useEffect, useState } from 'react';
import {
  changeOwnerPassword, connectSavedWhatsApp, connectWhatsApp, disconnectWhatsApp, getOwnerSettings, getOwnerSettingsAudit,
  getWhatsAppStatus, getWhatsAppReadiness, getSafepaySandboxStatus,
  updateOwnerSettings, verifyWhatsApp,
  connectWhapi, configureWhapiWebhook, disconnectWhapi, getWhapiReadiness,
  getWhapiStatus, getWhapiWebhookStatus, verifyWhapi,
} from '../../api/client.js';
import StaffManagement from '../staff/StaffManagement.jsx';
import ServiceConnections from './ServiceConnections.jsx';
import { AGENT_DISPLAY_NAMES } from '../assistant/agentDisplayName.js';

const AGENTS = [
  { id: 'customer_commerce', name: 'Customer & Commerce', description: 'Answers questions about saved demonstration orders.' },
  { id: 'inventory_logistics', name: AGENT_DISPLAY_NAMES.inventory_logistics, description: 'Answers questions about saved products and stock.' },
];

const AUDIT_FIELDS = {
  'business_profile.name': 'Brand name',
  'business_profile.contact': 'Business contact',
  'business_profile.currency': 'Currency preference',
  'business_profile.language': 'Language preference',
  'business_profile.delivery_options': 'Delivery options',
  'agent_settings.customer_commerce': 'Customer & Commerce agent',
  'agent_settings.inventory_logistics': `${AGENT_DISPLAY_NAMES.inventory_logistics} agent`,
  'thresholds.low_stock': 'Low-stock threshold',
  'thresholds.high_risk_score': 'High-risk score threshold',
  'approval_rules.review_all_orders': 'Review every order before booking',
  'return_policy.return_days': 'Return request window',
  'integrations.whatsapp.connected': 'WhatsApp connection saved',
  'integrations.whatsapp.verified': 'WhatsApp access rechecked',
  'integrations.whatsapp.needs_attention': 'WhatsApp access needs attention',
  'integrations.whatsapp.disconnected': 'WhatsApp credentials removed',
  'integrations.whapi.connected': 'Whapi channel connected',
  'integrations.whapi.verified': 'Whapi channel rechecked',
  'integrations.whapi.webhook_configured': 'Whapi webhook registered',
  'integrations.whapi.needs_attention': 'Whapi connection needs attention',
  'integrations.whapi.disconnected': 'Whapi credentials removed',
};

function policyFromSettings(settings) {
  return {
    lowStock: String(settings.thresholds?.low_stock ?? 5),
    highRiskScore: String(settings.thresholds?.high_risk_score ?? 50),
    returnDays: String(settings.return_policy?.return_days ?? 14),
    reviewAllOrders: !!settings.approval_rules?.review_all_orders,
  };
}

export default function SettingsPanel({ token, onProfileSaved, onSavingChange, onPasswordChanged }) {
  const [profile, setProfile] = useState(null);
  const [settingsSection, setSettingsSection] = useState('business');
  const [agents, setAgents] = useState(null);
  const [policy, setPolicy] = useState(null);
  const [savedPolicy, setSavedPolicy] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState('');
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [reload, setReload] = useState(0);
  const [auditItems, setAuditItems] = useState([]);
  const [auditLoading, setAuditLoading] = useState(true);
  const [auditError, setAuditError] = useState('');
  const [auditReload, setAuditReload] = useState(0);
  const [passwords, setPasswords] = useState({ current: '', next: '', confirm: '' });
  const [passwordBusy, setPasswordBusy] = useState(false);
  const [passwordError, setPasswordError] = useState('');
  const [whatsApp, setWhatsApp] = useState(null);
  const [whatsAppReadiness, setWhatsAppReadiness] = useState(null);
  const [whatsAppLoading, setWhatsAppLoading] = useState(true);
  const [whatsAppBusy, setWhatsAppBusy] = useState(false);
  const [whatsAppError, setWhatsAppError] = useState('');
  const [whatsAppNotice, setWhatsAppNotice] = useState('');
  const [whatsAppReload, setWhatsAppReload] = useState(0);
  const [credentials, setCredentials] = useState({ waba_id: '', phone_number_id: '', access_token: '' });
  const [whapi, setWhapi] = useState(null);
  const [whapiReadiness, setWhapiReadiness] = useState(null);
  const [whapiToken, setWhapiToken] = useState('');
  const [whapiSecret, setWhapiSecret] = useState('');
  const [whapiWebhook, setWhapiWebhook] = useState(null);
  const [whapiWebhookUrl, setWhapiWebhookUrl] = useState('');
  const [whapiWebhookLoading, setWhapiWebhookLoading] = useState(false);
  const [whapiWebhookError, setWhapiWebhookError] = useState('');
  const [whapiLoading, setWhapiLoading] = useState(true);
  const [whapiBusy, setWhapiBusy] = useState(false);
  const [whapiError, setWhapiError] = useState('');
  const [whapiNotice, setWhapiNotice] = useState('');
  const [whapiReload, setWhapiReload] = useState(0);
  const [safepayStatus, setSafepayStatus] = useState(null);
  const [safepayBusy, setSafepayBusy] = useState(true);
  const [safepayError, setSafepayError] = useState('');
  const [safepayReload, setSafepayReload] = useState(0);
  const controlBusy = !!saving || whatsAppBusy || whapiBusy || passwordBusy;

  useEffect(() => { onSavingChange(controlBusy); }, [controlBusy, onSavingChange]);

  useEffect(() => {
    setWhapiSecret('');
    setWhapiToken('');
    setWhapiWebhook(null);
    setWhapiWebhookUrl('');
    setWhapiWebhookError('');
  }, [token]);

  useEffect(() => {
    let active = true;
    getOwnerSettings(token)
      .then((settings) => {
        if (!active) return;
        setProfile(settings.business_profile);
        setAgents(settings.agent_settings);
        const currentPolicy = policyFromSettings(settings);
        setPolicy(currentPolicy);
        setSavedPolicy(currentPolicy);
      })
      .catch((err) => { if (active) setError(err.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [token, reload]);

  useEffect(() => {
    let active = true;
    setAuditLoading(true);
    setAuditError('');
    getOwnerSettingsAudit(token)
      .then((result) => { if (active) setAuditItems(Array.isArray(result.items) ? result.items : []); })
      .catch((err) => { if (active) setAuditError(err.message); })
      .finally(() => { if (active) setAuditLoading(false); });
    return () => { active = false; };
  }, [token, auditReload]);

  useEffect(() => {
    let active = true;
    getWhatsAppStatus(token)
      .then((status) => {
        if (!active) return;
        setWhatsApp(status);
        setCredentials({ waba_id: status.waba_id || '', phone_number_id: status.phone_number_id || '', access_token: '' });
      })
      .catch((err) => { if (active) setWhatsAppError(err.message); })
      .finally(() => { if (active) setWhatsAppLoading(false); });
    return () => { active = false; };
  }, [token, whatsAppReload]);

  useEffect(() => {
    let active = true;
    getWhatsAppReadiness(token)
      .then((status) => { if (active) setWhatsAppReadiness(status); })
      .catch(() => { if (active) setWhatsAppReadiness(null); });
    return () => { active = false; };
  }, [token, whatsAppReload]);

  useEffect(() => {
    let active = true;
    setWhapiLoading(true);
    getWhapiStatus(token)
      .then((status) => { if (active) setWhapi(status); })
      .catch((err) => { if (active) setWhapiError(err.message); })
      .finally(() => { if (active) setWhapiLoading(false); });
    getWhapiReadiness(token)
      .then((readiness) => { if (active) setWhapiReadiness(readiness); })
      .catch(() => { if (active) setWhapiReadiness(null); });
    return () => { active = false; };
  }, [token, whapiReload]);

  useEffect(() => {
    let active = true;
    if (whapi?.status !== 'whapi_connected') {
      setWhapiWebhook(null);
      setWhapiWebhookLoading(false);
      return () => { active = false; };
    }
    setWhapiWebhookLoading(true);
    setWhapiWebhookError('');
    getWhapiWebhookStatus(token)
      .then((status) => {
        if (!active) return;
        setWhapiWebhook(status);
        setWhapiWebhookUrl((current) => current || status.webhook_url || '');
      })
      .catch((err) => { if (active) setWhapiWebhookError(err.message); })
      .finally(() => { if (active) setWhapiWebhookLoading(false); });
    return () => { active = false; };
  }, [token, whapi?.status, whapiReload]);

  useEffect(() => {
    let active = true;
    setSafepayBusy(true);
    setSafepayError('');
    getSafepaySandboxStatus(token)
      .then((status) => { if (active) setSafepayStatus(status); })
      .catch((err) => { if (active) { setSafepayStatus(null); setSafepayError(err.message); } })
      .finally(() => { if (active) setSafepayBusy(false); });
    return () => { active = false; };
  }, [token, safepayReload]);

  async function saveProfile(event) {
    event.preventDefault();
    if (controlBusy || !profile) return;
    setError('');
    setSuccess('');
    if (profile.name.trim().length < 2) {
      setError('Enter a brand name of at least two characters.');
      return;
    }
    setSaving('profile');
    try {
      const settings = await updateOwnerSettings(token, {
        business_profile: { ...profile, name: profile.name.trim(), contact: profile.contact.trim(), currency: profile.currency.trim().toUpperCase() },
      });
      setProfile(settings.business_profile);
      onProfileSaved(settings.business_profile);
      setSuccess('Business profile saved.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving('');
    }
  }

  async function saveAgents(event) {
    event.preventDefault();
    if (controlBusy || !agents) return;
    setError('');
    setSuccess('');
    setSaving('agents');
    try {
      const settings = await updateOwnerSettings(token, { agent_settings: agents });
      setAgents(settings.agent_settings);
      setSuccess('Agent settings saved.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving('');
    }
  }

  async function savePolicy(event) {
    event.preventDefault();
    if (controlBusy || !policy || !savedPolicy) return;
    setError('');
    setSuccess('');
    const lowStock = Number(policy.lowStock);
    const highRiskScore = Number(policy.highRiskScore);
    if (!/^\d+$/.test(policy.lowStock) || !Number.isInteger(lowStock) || lowStock < 1 || lowStock > 1000) {
      setError('Enter a whole-number low-stock threshold from 1 to 1000.');
      return;
    }
    if (!/^\d+$/.test(policy.highRiskScore) || !Number.isInteger(highRiskScore) || highRiskScore < 1 || highRiskScore > 100) {
      setError('Enter a whole-number high-risk score threshold from 1 to 100.');
      return;
    }
    const returnDays = Number(policy.returnDays);
    if (!/^\d+$/.test(policy.returnDays) || !Number.isInteger(returnDays) || returnDays < 1 || returnDays > 90) {
      setError('Enter a whole-number return request window from 1 to 90 days.');
      return;
    }
    const thresholds = {};
    if (lowStock !== Number(savedPolicy.lowStock)) thresholds.low_stock = lowStock;
    if (highRiskScore !== Number(savedPolicy.highRiskScore)) thresholds.high_risk_score = highRiskScore;
    const returnPolicy = returnDays !== Number(savedPolicy.returnDays) ? { return_days: returnDays } : null;
    const approvalRules = policy.reviewAllOrders !== savedPolicy.reviewAllOrders ? { review_all_orders: policy.reviewAllOrders } : null;
    if (!Object.keys(thresholds).length && !returnPolicy && !approvalRules) {
      setSuccess('Order and stock rules are already up to date.');
      return;
    }
    setSaving('policy');
    try {
      const settings = await updateOwnerSettings(token, {
        ...(Object.keys(thresholds).length ? { thresholds } : {}),
        ...(returnPolicy ? { return_policy: returnPolicy } : {}),
        ...(approvalRules ? { approval_rules: approvalRules } : {}),
      });
      const saved = policyFromSettings(settings);
      setPolicy(saved);
      setSavedPolicy(saved);
      setSuccess('Order and stock rules saved.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving('');
    }
  }

  async function submitPasswordChange(event) {
    event.preventDefault();
    if (controlBusy) return;
    setPasswordError('');
    if (passwords.next.length < 12 || passwords.next.length > 128) {
      setPasswordError('New password must be 12 to 128 characters.');
      return;
    }
    if (passwords.next !== passwords.confirm) {
      setPasswordError('The new passwords do not match.');
      return;
    }
    if (passwords.current === passwords.next) {
      setPasswordError('Choose a different new password.');
      return;
    }
    setPasswordBusy(true);
    try {
      await changeOwnerPassword(token, { currentPassword: passwords.current, newPassword: passwords.next });
      setPasswords({ current: '', next: '', confirm: '' });
      // Changing the password invalidates every session, including this one.
      await onPasswordChanged();
    } catch (err) {
      setPasswordError(err.message);
    } finally {
      setPasswordBusy(false);
    }
  }

  async function connectChannel(event) {
    event.preventDefault();
    if (controlBusy) return;
    setWhatsAppBusy(true);
    setWhatsAppError('');
    setWhatsAppNotice('');
    try {
      const status = await connectWhatsApp(token, credentials);
      setWhatsApp(status);
      setWhatsAppReload((value) => value + 1);
      setCredentials({ waba_id: status.waba_id || '', phone_number_id: status.phone_number_id || '', access_token: '' });
      setWhatsAppNotice('Meta read access verified. Live messaging also needs a signed webhook and server-side configuration.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setCredentials((previous) => ({ ...previous, access_token: '' }));
      setWhatsAppError(err.message);
    } finally {
      setWhatsAppBusy(false);
    }
  }

  async function recheckChannel() {
    if (controlBusy) return;
    setWhatsAppBusy(true);
    setWhatsAppError('');
    setWhatsAppNotice('');
    try {
      const status = await verifyWhatsApp(token);
      setWhatsApp(status);
      setWhatsAppReload((value) => value + 1);
      setAuditReload((value) => value + 1);
      if (status.status === 'meta_read_verified') {
        setWhatsAppNotice('Meta read access verified again. This does not test messaging or webhooks.');
      } else {
        setWhatsAppError('Meta read access needs attention. Check the saved credentials and retry.');
      }
    } catch (err) {
      setWhatsAppError(err.message);
      setWhatsAppReload((value) => value + 1);
    } finally {
      setWhatsAppBusy(false);
    }
  }

  async function removeChannel() {
    if (controlBusy || !window.confirm('Remove the saved WhatsApp credentials from ShopSync AI? This does not disconnect the number at Meta.')) return;
    setWhatsAppBusy(true);
    setWhatsAppError('');
    setWhatsAppNotice('');
    try {
      const status = await disconnectWhatsApp(token);
      setWhatsApp(status);
      setWhatsAppReload((value) => value + 1);
      setCredentials({ waba_id: '', phone_number_id: '', access_token: '' });
      setWhatsAppNotice('Saved credentials removed from ShopSync AI. The Meta account was not changed.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setWhatsAppError(err.message);
    } finally {
      setWhatsAppBusy(false);
    }
  }

  async function connectWhapiChannel(event) {
    event.preventDefault();
    if (controlBusy) return;
    setWhapiBusy(true);
    setWhapiError('');
    setWhapiNotice('');
    setWhapiSecret('');
    try {
      const status = await connectWhapi(token, whapiToken);
      setWhapi(status);
      setWhapiSecret(status.webhook_secret);
      setWhapiWebhook(null);
      setWhapiWebhookUrl('');
      setWhapiNotice('Whapi channel verified. Enter your public HTTPS backend URL below to register its webhook.');
      setWhapiReload((value) => value + 1);
      setAuditReload((value) => value + 1);
    } catch (err) {
      setWhapiError(err.message);
    } finally {
      setWhapiToken('');
      setWhapiBusy(false);
    }
  }

  async function recheckWhapiChannel() {
    if (controlBusy) return;
    setWhapiBusy(true);
    setWhapiError('');
    setWhapiNotice('');
    try {
      const status = await verifyWhapi(token);
      setWhapi(status);
      setWhapiReload((value) => value + 1);
      setAuditReload((value) => value + 1);
      if (status.status === 'whapi_connected') {
        setWhapiNotice('Whapi channel and phone are paired. This recheck does not test delivery to your webhook.');
      } else {
        setWhapiError('Whapi channel needs attention. Check QR pairing or replace the channel token.');
      }
    } catch (err) {
      setWhapiError(err.message);
    } finally {
      setWhapiBusy(false);
    }
  }

  async function configureWhapiChannelWebhook(event) {
    event.preventDefault();
    if (controlBusy || whapiWebhookLoading || whapi?.status !== 'whapi_connected') return;
    setWhapiBusy(true);
    setWhapiWebhookError('');
    setWhapiNotice('');
    try {
      const status = await configureWhapiWebhook(token, whapiWebhookUrl.trim());
      setWhapiWebhook(status);
      setWhapiWebhookUrl(status.webhook_url || '');
      setWhapiNotice(status.provider_configured
        ? 'Webhook registration saved. Send a message from a second phone, then refresh delivery status to verify it reached ShopSync.'
        : 'Webhook registration was not confirmed. Refresh status or try again.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setWhapiWebhookError(err.message);
    } finally {
      setWhapiBusy(false);
    }
  }

  function refreshWhapiWebhookStatus() {
    if (controlBusy || whapiWebhookLoading) return;
    setWhapiReload((value) => value + 1);
  }

  async function removeWhapiChannel() {
    if (controlBusy || !window.confirm('Remove the saved Whapi credentials from ShopSync AI? This does not unlink the WhatsApp phone in Whapi.')) return;
    setWhapiBusy(true);
    setWhapiError('');
    setWhapiNotice('');
    setWhapiSecret('');
    try {
      setWhapi(await disconnectWhapi(token));
      setWhapiWebhook(null);
      setWhapiWebhookUrl('');
      setWhapiWebhookError('');
      setWhapiReload((value) => value + 1);
      setWhapiNotice('Saved Whapi credentials removed from ShopSync AI.');
      setAuditReload((value) => value + 1);
    } catch (err) {
      setWhapiError(err.message);
    } finally {
      setWhapiBusy(false);
    }
  }

  if (loading) return <div className="settings-panel"><p className="loading" role="status">Loading owner settings…</p></div>;
  if (!profile || !agents || !policy) return <div className="settings-panel"><p className="settings-message settings-message--error" role="alert">{error || 'Could not load settings.'}</p><button className="button button--secondary" type="button" onClick={() => { setError(''); setLoading(true); setReload((value) => value + 1); }}>Retry loading</button></div>;

  return (
    <div className="settings-panel" data-settings-section={settingsSection}>
      <p className="settings-lead">Your business profile, team and connected services. Choose a section to get started.</p>
      <nav className="settings-local-nav" aria-label="Settings sections">{[['business','Business'],['agents','Agents'],['rules','Order rules'],['team','Team'],['security','Security'],['connections','Connections'],['history','History']].map(([id,label]) => <button key={id} type="button" aria-current={settingsSection === id ? 'page' : undefined} disabled={controlBusy} onClick={() => setSettingsSection(id)}>{label}</button>)}</nav>
      {error && <p className="settings-message settings-message--error" role="alert">{error}</p>}
      {success && <p className="settings-message settings-message--success" role="status">{success}</p>}

      <form id="business-profile" className="settings-section settings-fields" data-setting-group="business" onSubmit={saveProfile}>
        <h3>Business profile</h3>
        <label htmlFor="brand-name">Brand name</label>
        <input id="brand-name" required minLength="2" maxLength="120" value={profile.name} onChange={(event) => setProfile({ ...profile, name: event.target.value })} disabled={controlBusy} />
        <label htmlFor="business-contact">Contact (optional)</label>
        <input id="business-contact" maxLength="100" value={profile.contact} onChange={(event) => setProfile({ ...profile, contact: event.target.value })} placeholder="Business phone or email" disabled={controlBusy} />
        <div className="settings-field-row">
          <div><label htmlFor="business-currency">Currency code</label><input id="business-currency" required minLength="3" maxLength="3" pattern="[a-zA-Z]{3}" value={profile.currency} onChange={(event) => setProfile({ ...profile, currency: event.target.value })} disabled={controlBusy} /></div>
          <div><label htmlFor="business-language">Preferred language</label><select id="business-language" value={profile.language} onChange={(event) => setProfile({ ...profile, language: event.target.value })} disabled={controlBusy}><option>English</option><option>Urdu</option><option>Roman Urdu</option></select></div>
        </div>
        <label htmlFor="business-delivery-options">Delivery options (optional)</label>
        <textarea id="business-delivery-options" rows="3" maxLength="500" value={profile.delivery_options || ''} onChange={(event) => setProfile({ ...profile, delivery_options: event.target.value })} placeholder="Example: Standard delivery in Lahore: PKR 250, 3–5 working days. Express: PKR 500, 1–2 working days." disabled={controlBusy} />
        <p className="settings-help">Customer chat quotes only these saved delivery details. Leave blank if delivery terms are not confirmed; those questions will go to the owner. Currency preferences do not convert saved PKR product prices.</p>
        <button className="button button--primary" type="submit" disabled={controlBusy}>{saving === 'profile' ? 'Saving…' : 'Save profile'}</button>
      </form>

      <form className="settings-section" data-setting-group="agents" onSubmit={saveAgents}>
        <h3 id="available-agents">Available agents</h3>
        <p className="settings-help">These switches control the two implemented read-only handlers. Other specialist agents will appear when they are implemented.</p>
        {AGENTS.map(({ id, name, description }) => (
          <label key={id} className="settings-agent">
            <span><strong>{name}</strong><small>{description}</small></span>
            <input type="checkbox" checked={!!agents[id]} onChange={(event) => setAgents({ ...agents, [id]: event.target.checked })} disabled={controlBusy} />
          </label>
        ))}
        {!agents.customer_commerce && !agents.inventory_logistics && <p className="settings-help settings-help--warning" role="note">With both agents off, owner chat cannot answer requests until you turn one back on.</p>}
        <button className="button button--primary" type="submit" disabled={controlBusy}>{saving === 'agents' ? 'Saving…' : 'Save agent settings'}</button>
      </form>

      <form className="settings-section settings-fields" data-setting-group="rules" onSubmit={savePolicy}>
        <h3 id="business-rules">Order and stock rules</h3>
        <label className="settings-agent"><span><strong>Review every order before booking</strong><small>Hold confirmed requests for your approval before reducing stock or recording a sale.</small></span><input type="checkbox" checked={policy.reviewAllOrders} onChange={(event) => setPolicy({ ...policy, reviewAllOrders: event.target.checked })} disabled={controlBusy} /></label>
        <p className="settings-help">Orders with a fraud score above the high-risk threshold wait for owner approval. Orders at or below it confirm after the customer or owner confirms the details. Return and refund requests still need your decision.</p>
        <div className="settings-field-row">
          <div>
            <label htmlFor="low-stock-threshold">Low-stock threshold</label>
            <input id="low-stock-threshold" type="number" min="1" max="1000" step="1" required value={policy.lowStock} onChange={(event) => setPolicy({ ...policy, lowStock: event.target.value })} disabled={controlBusy} />
          </div>
          <div>
            <label htmlFor="high-risk-threshold">High-risk score threshold</label>
            <input id="high-risk-threshold" type="number" min="1" max="100" step="1" required value={policy.highRiskScore} onChange={(event) => setPolicy({ ...policy, highRiskScore: event.target.value })} disabled={controlBusy} />
          </div>
        </div>
        <label htmlFor="return-request-days">Return or refund request window (days)</label>
        <input id="return-request-days" type="number" min="1" max="90" step="1" required value={policy.returnDays} onChange={(event) => setPolicy({ ...policy, returnDays: event.target.value })} disabled={controlBusy} />
        <p className="settings-help">The window starts when the order ships, or when it is placed if it has not shipped yet. A customer request still needs your decision.</p>
        <button className="button button--primary" type="submit" disabled={controlBusy}>{saving === 'policy' ? 'Saving…' : 'Save order and stock rules'}</button>
      </form>

      <StaffManagement token={token} />
      <ServiceConnections token={token} onChanged={() => setAuditReload((value) => value + 1)} />

      <section className="settings-section" aria-labelledby="settings-audit-title" data-setting-group="history">
        <h3 id="settings-audit-title">Settings history</h3>
        <p className="settings-help">Recent profile, agent, rule and WhatsApp connection changes; passwords and access tokens are never shown here.</p>
        {auditLoading ? <p className="loading" role="status">Loading settings history…</p> : auditError ? <p className="settings-message settings-message--error" role="alert">{auditError}</p> : auditItems.length ? (
          <ul className="guide-list">
            {auditItems.map((entry) => {
              const fields = Array.isArray(entry.changes)
                ? entry.changes.filter((field) => Object.hasOwn(AUDIT_FIELDS, field)).map((field) => AUDIT_FIELDS[field]) : [];
              const at = new Date(entry.created_at);
              return <li key={entry.id}><strong>{Number.isNaN(at.getTime()) ? 'Unknown time' : at.toLocaleString()}</strong>: {fields.length ? fields.join(', ') : 'Settings updated'}</li>;
            })}
          </ul>
        ) : <p className="settings-help">No changes recorded yet.</p>}
        <button className="button button--secondary" type="button" onClick={() => setAuditReload((value) => value + 1)} disabled={auditLoading || controlBusy}>Refresh history</button>
      </section>

      <form className="settings-section settings-fields" data-setting-group="security" onSubmit={submitPasswordChange}>
        <h3 id="account-security">Change password</h3>
        <p className="settings-help">After changing it, all sessions end and you will sign in again.</p>
        {passwordError && <p className="settings-message settings-message--error" role="alert">{passwordError}</p>}
        <label htmlFor="current-password">Current password</label>
        <input id="current-password" type="password" autoComplete="current-password" required value={passwords.current} onChange={(event) => setPasswords({ ...passwords, current: event.target.value })} disabled={controlBusy} />
        <label htmlFor="new-password">New password</label>
        <input id="new-password" type="password" autoComplete="new-password" minLength="12" maxLength="128" required value={passwords.next} onChange={(event) => setPasswords({ ...passwords, next: event.target.value })} disabled={controlBusy} />
        <label htmlFor="confirm-new-password">Confirm new password</label>
        <input id="confirm-new-password" type="password" autoComplete="new-password" minLength="12" maxLength="128" required value={passwords.confirm} onChange={(event) => setPasswords({ ...passwords, confirm: event.target.value })} disabled={controlBusy} />
        <button className="button button--primary" type="submit" disabled={controlBusy}>{passwordBusy ? 'Changing…' : 'Change password'}</button>
      </form>

      <section className="settings-section settings-fields" aria-labelledby="whatsapp-settings-title" data-setting-group="connections">
        <h3 id="whatsapp-settings-title">WhatsApp Business API</h3>
        <button className="button button--secondary" type="button" disabled={controlBusy} onClick={async () => { setWhatsAppBusy(true); setWhatsAppError(''); try { await connectSavedWhatsApp(token); setWhatsAppReload(value => value + 1); } catch (error) { setWhatsAppError(error.message); } finally { setWhatsAppBusy(false); } }}>Verify WhatsApp using saved server credentials</button>
        <p className="settings-help">Verify access to your WhatsApp Business Account and phone number. Live customer messaging requires a signed public HTTPS webhook, Meta messaging permissions and private server configuration; this read-access check alone does not enable sending.</p>
        {whatsAppLoading ? <p className="loading" role="status">Loading WhatsApp status…</p> : <>
          {whatsApp && <p className="settings-channel-status" role="status"><strong>Status: </strong>{whatsApp.status === 'meta_read_verified' ? 'Meta read access last verified' : whatsApp.status === 'needs_attention' ? 'Verification needs attention' : 'Not connected'}{whatsApp.verified_name ? ` · ${whatsApp.verified_name}` : ''}{whatsApp.display_phone_number ? ` · ${whatsApp.display_phone_number}` : ''}{whatsApp.verified_at ? ` · Checked ${new Date(whatsApp.verified_at).toLocaleString()}` : ''}</p>}
          {whatsAppReadiness && <p className="settings-help" role="note">Local WhatsApp setup: {whatsAppReadiness.local_prerequisites_ready ? 'configured' : 'incomplete'}. {[
            ['live mode', whatsAppReadiness.live_mode_enabled],
            ['persistent MongoDB', whatsAppReadiness.persistent_database_configured],
            ['webhook secrets', whatsAppReadiness.webhook_secrets_configured],
            ['verified connection', whatsAppReadiness.verified_connection],
          ].map(([label, ready]) => `${label}: ${ready ? 'yes' : 'no'}`).join(' · ')}. Confirm the Meta webhook subscription and live message delivery separately.</p>}
          {whatsAppError && <p className="settings-message settings-message--error" role="alert">{whatsAppError}</p>}
          {whatsAppNotice && <p className="settings-message settings-message--success" role="status">{whatsAppNotice}</p>}
          {whatsApp ? <>
            <form className="settings-channel-form" onSubmit={connectChannel}>
              <label htmlFor="whatsapp-waba">WhatsApp Business Account ID</label>
              <p id="whatsapp-account-help" className="settings-help">Meta's API Setup may show this as a Messaging account ID. Verify and save checks this ID and the phone number ID together.</p>
              <input id="whatsapp-waba" aria-describedby="whatsapp-account-help" required pattern="[0-9]{5,25}" maxLength="25" inputMode="numeric" autoComplete="off" value={credentials.waba_id} onChange={(event) => setCredentials({ ...credentials, waba_id: event.target.value })} disabled={controlBusy} />
              <label htmlFor="whatsapp-phone-id">Phone number ID</label>
              <input id="whatsapp-phone-id" required pattern="[0-9]{5,25}" maxLength="25" inputMode="numeric" autoComplete="off" value={credentials.phone_number_id} onChange={(event) => setCredentials({ ...credentials, phone_number_id: event.target.value })} disabled={controlBusy} />
              <label htmlFor="whatsapp-token">Meta access token</label>
              <input id="whatsapp-token" type="password" required minLength="20" maxLength="4096" autoComplete="off" value={credentials.access_token} onChange={(event) => setCredentials({ ...credentials, access_token: event.target.value })} disabled={controlBusy} placeholder="Enter a new token to verify or replace the connection" />
              <button className="button button--primary" type="submit" disabled={controlBusy}>{whatsAppBusy ? 'Checking…' : 'Verify and save'}</button>
            </form>
            {whatsApp.status !== 'not_connected' && <div className="settings-channel-actions">
              <button className="button button--secondary" type="button" onClick={recheckChannel} disabled={controlBusy || !!credentials.access_token}>Recheck saved token</button>
              <button className="button button--quiet" type="button" onClick={removeChannel} disabled={controlBusy}>Remove saved connection</button>
            </div>}
          </> : <button className="button button--secondary" type="button" onClick={() => { setWhatsAppError(''); setWhatsAppLoading(true); setWhatsAppReload((value) => value + 1); }}>Retry loading</button>}
        </>}
      </section>

      <section className="settings-section settings-fields" aria-labelledby="whapi-settings-title" data-setting-group="connections">
        <h3 id="whapi-settings-title">Whapi.Cloud (WhatsApp linked device)</h3>
        <p className="settings-help">Pair your business phone with a Whapi channel on its dashboard, then paste that channel's token here. The token and webhook secret stay encrypted on the backend; this is separate from the Meta connection above.</p>
        {whapiLoading ? <p className="loading" role="status">Checking Whapi channel…</p> : <>
          {whapi && <p className="settings-channel-status" role="status"><strong>Status: </strong>{whapi.status === 'whapi_connected' ? 'Phone paired with Whapi · webhook delivery still needs testing' : whapi.status === 'needs_attention' ? 'Connection needs attention' : 'Not connected'}{whapi.phone_number_id ? ` · +${whapi.phone_number_id}` : ''}{whapi.whapi_channel_id ? ` · ${whapi.whapi_channel_id}` : ''}{whapi.verified_at ? ` · Checked ${new Date(whapi.verified_at).toLocaleString()}` : ''}</p>}
          {whapiReadiness && !whapiReadiness.persistent_database_configured && <p className="settings-message settings-message--error" role="note">Configure a persistent MongoDB connection (MONGODB_URI) before connecting a live Whapi channel.</p>}
          {whapiError && <p className="settings-message settings-message--error" role="alert">{whapiError}</p>}
          {whapiNotice && <p className="settings-message settings-message--success" role="status">{whapiNotice}</p>}
          {whapi ? <>
            <form className="settings-channel-form" onSubmit={connectWhapiChannel}>
              <label htmlFor="whapi-channel-token">Whapi channel token</label>
              <input id="whapi-channel-token" type="password" required minLength="16" maxLength="4096" autoComplete="off" value={whapiToken} onChange={(event) => setWhapiToken(event.target.value)} disabled={controlBusy || !whapiReadiness?.persistent_database_configured} placeholder="Paste the token from your Whapi channel" />
              <button className="button button--primary" type="submit" disabled={controlBusy || !whapiReadiness?.persistent_database_configured}>{whapiBusy ? 'Checking…' : 'Connect Whapi channel'}</button>
            </form>
            {whapi.status !== 'not_connected' && <div className="settings-channel-actions">
              <button className="button button--secondary" type="button" onClick={recheckWhapiChannel} disabled={controlBusy || !!whapiToken}>Recheck saved channel</button>
              <button className="button button--quiet" type="button" onClick={removeWhapiChannel} disabled={controlBusy}>Remove saved Whapi connection</button>
            </div>}
            {whapi.status === 'whapi_connected' && <>
              <p className="settings-help">Expose the <strong>backend</strong> on a public HTTPS URL before registering this webhook. A local <code>127.0.0.1:8000</code> address or the frontend URL will not receive Whapi callbacks. The saved channel token and secret are used on the server; you do not need to paste either again.</p>
              <form className="settings-channel-form" onSubmit={configureWhapiChannelWebhook}>
                <label htmlFor="whapi-webhook-url">Public backend webhook URL</label>
                <input id="whapi-webhook-url" type="url" required maxLength="2048" autoComplete="url" placeholder="https://your-public-domain/api/webhooks/whapi" value={whapiWebhookUrl} onChange={(event) => setWhapiWebhookUrl(event.target.value)} disabled={controlBusy} />
                <p className="settings-help">Use the public HTTPS host forwarding to your FastAPI port 8000, followed by <code>/api/webhooks/whapi</code>. Registration preserves other webhooks on this Whapi channel.</p>
                <button className="button button--primary" type="submit" disabled={controlBusy || whapiWebhookLoading}>{whapiBusy ? 'Registering…' : 'Configure Whapi webhook'}</button>
              </form>
              {whapiWebhookLoading ? <p className="loading" role="status">Checking webhook registration…</p>
                : whapiWebhookError ? <p className="settings-message settings-message--error" role="alert">{whapiWebhookError}</p>
                  : <p className="settings-channel-status" role="status"><strong>Webhook: </strong>{whapiWebhook?.delivery_verified
                    ? 'Customer messages reached this server'
                    : whapiWebhook?.provider_configured
                      ? 'Last registered in Whapi; waiting for a customer message'
                      : 'No ShopSync webhook registration recorded'}
                    {whapiWebhook?.webhook_url ? ` · ${whapiWebhook.webhook_url}` : ''}
                    {whapiWebhook?.delivery_verified && whapiWebhook.last_received_at ? ` · Last received ${new Date(whapiWebhook.last_received_at).toLocaleString()}` : ''}</p>}
              <button className="button button--secondary" type="button" onClick={refreshWhapiWebhookStatus} disabled={controlBusy || whapiWebhookLoading}>Refresh delivery status</button>
              {whapiSecret && <details>
                <summary>Manual setup secret (optional; shown only after connecting)</summary>
                <div className="settings-channel-form">
                  <p className="settings-help">If you prefer manual setup in Whapi, use Body mode, messages.post and statuses.post events, and the header <code>X-ShopSync-Whapi-Secret</code>. Automatic configuration above uses this saved secret without exposing it again.</p>
                  <label htmlFor="whapi-webhook-secret">Webhook header secret (shown only once)</label>
                  <input id="whapi-webhook-secret" type="text" readOnly value={whapiSecret} onFocus={(event) => event.target.select()} />
                </div>
              </details>}
            </>}
          </> : <button className="button button--secondary" type="button" onClick={() => { setWhapiError(''); setWhapiReload((value) => value + 1); }}>Retry loading</button>}
        </>}
      </section>

      <section className="settings-section" aria-labelledby="safepay-settings-title" data-setting-group="connections">
        <h3 id="safepay-settings-title">Safepay TEST MODE</h3>
        <p className="settings-help">Read-only sandbox checkout readiness. Test credentials and webhook secret stay on the backend; this status does not indicate a live payment account or a successful payment.</p>
        {safepayBusy ? <p className="loading" role="status">Checking test checkout…</p>
          : safepayError ? <p className="settings-message settings-message--error" role="alert">{safepayError}</p>
          : <p className="settings-channel-status" role="status"><strong>Status: </strong>{safepayStatus?.ready
            ? 'Sandbox checkout configured; provider not yet tested'
            : safepayStatus?.enabled
              ? 'Test mode enabled; server setup needs attention'
              : 'Disabled on the backend'}</p>}
        <button className="button button--secondary" type="button" disabled={safepayBusy} onClick={() => setSafepayReload((value) => value + 1)}>Refresh test status</button>
      </section>
    </div>
  );
}
