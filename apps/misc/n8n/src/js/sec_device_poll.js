//@include lib_common
//@include lib_unifi
//@include lib_llm
// Every 5 minutes: clients the UniFi controller has never seen before. The
// first run records everything known (active + historical) as a baseline and
// notifies nothing. Guest-network clients are recorded but not announced.
const state = $getWorkflowStaticData('global');
state.known = state.known || {};
state.blocked = state.blocked || {};
if (!(env('UNIFI_USERNAME') && env('UNIFI_PASSWORD'))) return [];
const unifi = unifiClient();
let active = [];
let historical = [];
try {
  await unifi.login();
  active = await unifi.get('/stat/sta');
  if (!state.baselined) historical = await unifi.get('/rest/user');
} finally {
  await unifi.logout();
}
const now = Date.now();
if (!state.baselined) {
  for (const c of [...historical, ...active]) if (c.mac) state.known[c.mac] = { at: now, baseline: true };
  state.baselined = new Date(now).toISOString();
  return [{ json: { baseline: Object.keys(state.known).length } }];
}
const randomMac = (mac) => /^[0-9a-f]([26ae])/i.test(mac || '');
const fresh = active.filter((c) => c.mac && !state.known[c.mac]);
const cap = Number(env('SEC_MAX_NOTIFICATIONS_PER_RUN', '5'));
const schema = {
  type: 'object',
  properties: { summary: { type: 'string' }, concern: { type: 'string', enum: ['low', 'medium', 'high'] } },
  required: ['summary', 'concern'],
};
const system = 'A device joined a home network for the first time. In two plain-text sentences (no markdown), say what it probably is from the vendor, fingerprint and hostname, and whether it fits the network it joined (IoT devices on IoT, phones/laptops on the main LAN, unknown devices on a trusted VLAN are a concern). A randomized (private) MAC means a phone or laptop using MAC privacy, not necessarily a new person. Concern: low, medium or high.';
const out = [];
for (const c of fresh) {
  state.known[c.mac] = { at: now, network: c.network || c.last_connection_network_name || '' };
  if (c.is_guest) continue;
  if (out.length >= cap) continue;
  const facts = {
    vendor: c.oui || c.dev_vendor || '', os: c.os_name || '', fingerprint_category: c.dev_cat || '', hostname: c.hostname || c.name || '',
    network: c.network || c.last_connection_network_name || '', vlan: c.vlan, wired: Boolean(c.is_wired), ssid: c.essid || '',
    switch_port: c.sw_port || null, ip: c.ip || c.last_ip || '', randomized_mac: randomMac(c.mac),
  };
  let a;
  try {
    a = await llmJson(system, facts, schema, 250);
    a.model = env('LLM_MODEL');
  } catch (error) {
    a = { summary: `Local model unavailable (${errText(error)}).`, concern: 'medium', model: 'fallback' };
  }
  const label = facts.hostname || facts.vendor || c.mac;
  await notify('SECURITY', {
    title: `New device: ${label} on ${facts.network || 'unknown network'} (${a.concern})`,
    message: [
      a.summary,
      '',
      `MAC ${c.mac}${facts.randomized_mac ? ' (randomized/private)' : ''} · vendor ${facts.vendor || 'unknown'}${facts.os ? ` · ${facts.os}` : ''}`,
      `Network ${facts.network || '?'} (VLAN ${facts.vlan ?? '?'}) · ${facts.wired ? `wired, switch port ${facts.switch_port ?? '?'}` : `Wi-Fi ${facts.ssid || '?'}`} · IP ${facts.ip || '?'}`,
      `Model: ${a.concern} concern (${a.model})`,
    ].join('\n'),
    priority: a.concern === 'high' ? 4 : 3,
    actions: [
      { action: 'http', label: 'Block device', url: actionUrl('security/device', { a: 'dev_block', mac: c.mac, n: label.slice(0, 40) }) },
    ],
  });
  out.push({ json: { mac: c.mac, concern: a.concern } });
}
// Forget clients not seen for a year so the ledger cannot grow forever.
for (const [mac, k] of Object.entries(state.known)) if (now - k.at > 365 * 86400000 && !active.some((c) => c.mac === mac)) delete state.known[mac];
return out;
