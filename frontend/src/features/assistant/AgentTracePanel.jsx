import './owner-review.css';
import { AGENT_DISPLAY_NAMES } from './agentDisplayName.js';

const NAMES = {
  ...AGENT_DISPLAY_NAMES,
  inventory_agent: AGENT_DISPLAY_NAMES.inventory_logistics,
  commerce_agent: AGENT_DISPLAY_NAMES.customer_commerce,
  load_context: 'Owner context',
  classify: 'Intent classification',
  route: 'Request routing',
  approval: 'Approval check',
  compose: 'Compose answer',
  clarify: 'Clarification',
  persist: 'Save run',
  review_inventory: 'Supply Chain & Operations owner review',
  review_commerce: 'Commerce owner review',
};

function checkpointTime(value) {
  const date = new Date(value || '');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export default function AgentTracePanel({ events, loading, error, checkpointRuns, checkpointLoading, checkpointError }) {
  return (
    <section className="agent-trace" aria-label="Owner conversation agent trace">
      <h3>Agent trace</h3>
      <p>Saved steps and owner review decisions for this conversation. Message and customer contents are omitted.</p>
      {loading && <span role="status">Loading trace…</span>}
      {error && <span role="alert">{error}</span>}
      {!loading && !error && events.length === 0 && <span>No trace events saved yet.</span>}
      {!loading && !error && events.length > 0 && (
        <ol className="agent-trace__events">
          {events.slice(-30).map((event, index) => (
            <li key={`${event.at || 'event'}-${event.node || 'node'}-${index}`}>
              <strong>{NAMES[event.agent_code] || NAMES[event.node] || event.agent_code || event.node || 'Graph step'}</strong>
              <span>{event.decision || event.status || 'completed'}</span>
              {Number.isFinite(event.duration_ms) && <span>{Math.round(event.duration_ms)} ms</span>}
            </li>
          ))}
        </ol>
      )}
      <div className="agent-trace__checkpoints">
        <h4>Checkpoint history</h4>
        <p>Read-only snapshots of graph steps; no request or customer content is shown here.</p>
        {checkpointLoading && <span role="status">Loading checkpoints…</span>}
        {checkpointError && <span role="alert">{checkpointError}</span>}
        {!checkpointLoading && !checkpointError && checkpointRuns.length === 0 && <span>No checkpoints saved yet.</span>}
        {!checkpointLoading && !checkpointError && checkpointRuns.slice(0, 3).map((run) => (
          <div className="agent-trace__run" key={run.run_id}>
            <strong>Run: {run.status || 'unknown'}</strong>
            <ol className="agent-trace__events">
              {(run.checkpoints || []).slice(0, 8).map((point) => (
                <li key={point.checkpoint_id || `${run.run_id}-${point.step}`}>
                  <strong>Step {point.step ?? '—'}</strong>
                  <span>{(point.nodes || []).map((node) => NAMES[node] || node).join(', ') || 'Started'}</span>
                  <time dateTime={point.created_at || undefined}>{checkpointTime(point.created_at)}</time>
                </li>
              ))}
            </ol>
          </div>
        ))}
      </div>
    </section>
  );
}
