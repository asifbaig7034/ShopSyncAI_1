// Keep the persisted agent codes stable while presenting the project's
// specialist names consistently throughout the owner workspace.
export const AGENT_DISPLAY_NAMES = Object.freeze({
  inventory_logistics: 'Supply Chain & Operations',
  customer_commerce: 'Customer & Commerce',
});

export function agentDisplayName(code) {
  return AGENT_DISPLAY_NAMES[code] || code || 'Agent';
}
