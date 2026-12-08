//@include lib_common
//@include lib_tech
//@include lib_misp
//@include lib_loki
//@include lib_unifi
//@include lib_llm
// Every 15 minutes: names looked up through Technitium (all four pods keep
// their own query log) that MISP lists as indicators (domain/hostname, to_ids),
// matching the name itself or any parent domain. Every looked-up name also
// goes to the observation ledger for the daily MISP retro-hunt.
const state = $getWorkflowStaticData('global');
for (const key of ['notified', 'ignored']) state[key] = state[key] || {};
const now = Date.now();
for (const [d, t] of Object.entries(state.ignored)) if (t < now) delete state.ignored[d];
for (const [d, t] of Object.entries(state.notified)) if (now - t > 30 * 86400000) delete state.notified[d];
const SKIP = /(\.internal\.white\.fm|\.cluster\.local|\.in-addr\.arpa|\.ip6\.arpa|\.local|\.lan|\.home\.arpa)$/;
const start = new Date(now - 16 * 60 * 1000).toISOString();
const seen = {};   // qname -> Set(client)
const errors = [];
for (const i of TECH_PODS) {
  let token;
  try {
    token = await techLogin(i);
    // Newest first by row id and stop past the window: a `start` filter
    // scans the whole SQLite table (minutes on a 2M-row log); this takes ms.
    let older = false;
    for (let page = 1; page <= 20 && !older; page += 1) {
      const r = await techApi(i, token, '/api/logs/query', {
        name: 'Query Logs (Sqlite)', classPath: 'QueryLogsSqlite.App', entriesPerPage: 5000, pageNumber: page, descendingOrder: 'true',
      });
      for (const e of r.entries || []) {
        if (String(e.timestamp) < start) { older = true; break; }
        const q = String(e.qname || '').toLowerCase().replace(/\.$/, '');
        if (!q || SKIP.test(q) || !q.includes('.')) continue;
        (seen[q] = seen[q] || new Set()).add(e.clientIpAddress);
      }
      if (!r.totalPages || page >= r.totalPages) break;
    }
  } catch (error) {
    errors.push(errText(error));
  } finally {
    if (token) await techLogout(i, token);
  }
}
const names = Object.keys(seen);
await ledger('domain', 'dns', ledgerNew(state, 'domain', names));
// The name and its parents down to the registrable-looking last two labels.
const candidates = new Set();
for (const n of names) {
  const parts = n.split('.');
  for (let k = 0; k <= parts.length - 2; k += 1) candidates.add(parts.slice(k).join('.'));
}
const hits = candidates.size ? await mispSearch([...candidates], ['domain', 'hostname']) : [];
if (errors.length) console.log(`Technitium errors: ${errors.join('; ')}`);
if (!hits.length) return [{ json: { names: names.length, hits: 0, errors } }];
// Group hits per indicator, with the names and clients that matched it.
const byIoc = {};
for (const h of hits) {
  const g = byIoc[h.value] || (byIoc[h.value] = { ioc: h.value, events: {}, names: new Set(), clients: new Set() });
  g.events[h.event.id] = h.event.info || `event ${h.event.id}`;
  for (const n of names) if (n === h.value || n.endsWith(`.${h.value}`)) { g.names.add(n); seen[n].forEach((c) => g.clients.add(c)); }
}
// Client IP -> UniFi device name/MAC for the message.
let clients = [];
try {
  const unifi = unifiClient();
  try { await unifi.login(); clients = await unifi.get('/stat/sta'); } finally { await unifi.logout(); }
} catch (error) {
  console.log(`UniFi lookup failed: ${errText(error)}`);
}
const device = (ip) => clients.find((c) => c.ip === ip) || null;
const schema = { type: 'object', properties: { summary: { type: 'string' }, severity: { type: 'string', enum: ['low', 'medium', 'high'] } }, required: ['summary', 'severity'] };
const system = 'A device on a home network looked up a domain that a threat-intel feed in MISP lists as an indicator. In two or three plain-text sentences (no markdown), say what the listing suggests (phishing, malware C2, tracking, etc. from the event names), which device did it, and how worried to be; a single lookup can come from an ad, a link preview or a security scanner. Severity low, medium or high.';
const cap = Number(env('SEC_MAX_NOTIFICATIONS_PER_RUN', '5'));
const out = [];
for (const g of Object.values(byIoc)) {
  if (state.ignored[g.ioc] || (state.notified[g.ioc] && now - state.notified[g.ioc] < Number(env('SEC_RENOTIFY_HOURS', '12')) * 3600000)) continue;
  if (out.length >= cap) break;
  const devs = [...g.clients].map((ip) => { const d = device(ip); return { ip, name: d ? (d.name || d.hostname || d.oui || d.mac) : '', mac: d ? d.mac : '', network: d ? d.network : '' }; });
  const facts = { indicator: g.ioc, matched_names: [...g.names].slice(0, 5), misp_events: Object.values(g.events).slice(0, 5), devices: devs.slice(0, 5) };
  let a;
  try {
    a = await llmJson(system, facts, schema, 300);
    a.model = env('LLM_MODEL');
  } catch (error) {
    a = { summary: `Local model unavailable (${errText(error)}).`, severity: 'medium', model: 'fallback' };
  }
  const actions = [
    { action: 'http', label: 'Block domain', url: actionUrl('security/dns', { a: 'dns_block', d: g.ioc }) },
    { action: 'http', label: 'Ignore 7d', url: actionUrl('security/dns', { a: 'dns_ignore', d: g.ioc }) },
  ];
  const first = devs.find((d) => d.mac);
  if (first) actions.push({ action: 'http', label: `Block ${String(first.name || first.mac).slice(0, 20)}`, url: actionUrl('security/device', { a: 'dev_block', mac: first.mac, n: String(first.name || first.mac).slice(0, 40) }) });
  await notify('SECURITY', {
    title: `DNS: ${g.ioc} looked up (${a.severity})`,
    message: [
      a.summary,
      '',
      `Names: ${[...g.names].slice(0, 5).join(', ')}`,
      `Devices: ${devs.slice(0, 5).map((d) => `${d.name || '?'} (${d.ip}${d.network ? `, ${d.network}` : ''})`).join('; ')}`,
      `MISP: ${Object.entries(g.events).slice(0, 3).map(([id, info]) => `#${id} ${info}`).join(' · ')}`,
      `Model: ${a.severity} (${a.model})`,
    ].join('\n').slice(0, 3500),
    priority: a.severity === 'high' ? 4 : 3,
    actions,
  });
  state.notified[g.ioc] = now;
  out.push({ json: { ioc: g.ioc, severity: a.severity } });
}
return out;
