//@include lib_common
//@include lib_loki
//@include lib_llm
// Daily 05:00 (after the 02:30 MISP feed fetch): indicators MISP added or
// updated in the last day (IPs and domains, to_ids) checked against the last
// 30 days of the observation ledger (job="n8n_observed": public clients of the
// gateway, alerting IPs, DNS lookups). A hit means something that is now known
// bad already talked to us, or we to it.
const state = $getWorkflowStaticData('global');
state.reported = state.reported || {};
const now = Date.now();
for (const [k, t] of Object.entries(state.reported)) if (now - t > 90 * 86400000) delete state.reported[k];
const iocs = {};
for (let page = 1; page <= 10; page += 1) {
  const res = await helpers.httpRequest({
    method: 'POST', url: `${env('MISP_URL')}/attributes/restSearch`, json: true, timeout: 120000, skipSslCertificateValidation: true,
    headers: { Authorization: env('MISP_API_KEY'), Accept: 'application/json' },
    body: { returnFormat: 'json', timestamp: env('RETRO_IOC_WINDOW', '1d'), type: ['ip-src', 'ip-dst', 'domain', 'hostname'], to_ids: 1, limit: 10000, page, includeContext: false },
  });
  const attrs = (res.response && res.response.Attribute) || [];
  for (const a of attrs) {
    const v = String(a.value).toLowerCase();
    if (!iocs[v]) iocs[v] = { value: v, kind: a.type.startsWith('ip') ? 'ip' : 'domain', events: {} };
    iocs[v].events[a.event_id] = (a.Event && a.Event.info) || `event ${a.event_id}`;
  }
  if (attrs.length < 10000) break;
}
const total = Object.keys(iocs).length;
if (!total) return [{ json: { iocs: 0 } }];
// Walk the ledger one day at a time and intersect in memory.
const hits = {};
for (let d = 0; d < 30; d += 1) {
  const end = now - d * 86400000;
  const streams = await lokiRange('{job="n8n_observed"}', end - 86400000, end, 5000);
  for (const s of streams) {
    const kind = (s.stream && s.stream.kind) || '';
    for (const [ts, line] of s.values || []) {
      const source = (line.match(/source=(\S+)/) || [])[1] || '?';
      for (const v of (line.split(' values= ')[1] || '').split(' ')) {
        const key = v.toLowerCase();
        if (!key) continue;
        // Domains: the name or any parent can be the indicator.
        const cands = kind === 'domain' ? key.split('.').map((_, i, p) => p.slice(i).join('.')).filter((x) => x.includes('.')) : [key];
        for (const c of cands) {
          if (!iocs[c]) continue;
          const h = hits[c] || (hits[c] = { ...iocs[c], first: Infinity, last: 0, sources: new Set(), names: new Set() });
          const t = Math.floor(Number(ts) / 1e6);
          h.first = Math.min(h.first, t);
          h.last = Math.max(h.last, t);
          h.sources.add(source);
          if (c !== key) h.names.add(key);
        }
      }
    }
  }
}
const found = Object.values(hits).filter((h) => !state.reported[h.value]).sort((a, b) => b.last - a.last);
if (!found.length) return [{ json: { iocs: total, hits: 0 } }];
const schema = { type: 'object', properties: { summary: { type: 'string' } }, required: ['summary'] };
let summary;
try {
  summary = (await llmJson('Threat-intel feeds just listed indicators that a home network already saw in the last 30 days (edge = public client of its websites, alerts = triggered an IDS/CrowdSec alert, dns = looked up by a device). In at most four plain-text sentences (no markdown), say what the listings suggest and which matches deserve action first.',
    found.slice(0, 15).map((h) => ({ indicator: h.value, kind: h.kind, seen_by: [...h.sources], last_seen: new Date(h.last).toISOString(), listings: Object.values(h.events).slice(0, 3), names: [...h.names].slice(0, 3) })),
    schema, 500)).summary;
} catch (error) {
  summary = `Local model unavailable (${errText(error)}).`;
}
const lines = found.slice(0, 15).map((h) => `• ${h.value} (${h.kind}, ${[...h.sources].join('/')}, last ${new Date(h.last).toISOString().slice(0, 10)}) - ${Object.values(h.events)[0]}`);
const actions = found.slice(0, 3).map((h) => (h.kind === 'ip'
  ? { action: 'http', label: `Block ${h.value}`, url: actionUrl('security/decision', { a: 'block', ip: h.value }) }
  : { action: 'http', label: `Block ${h.value.slice(0, 24)}`, url: actionUrl('security/dns', { a: 'dns_block', d: h.value }) }));
await notify('SECURITY', {
  title: `Retro-hunt: ${found.length} newly listed indicator(s) already seen here`,
  message: [summary, '', ...lines, found.length > 15 ? `…and ${found.length - 15} more` : '', '', `${total} new MISP indicators checked against 30 days.`].filter((x) => x !== '').join('\n').slice(0, 3500),
  priority: found.some((h) => h.sources.has('dns') || h.sources.has('alerts')) ? 4 : 3,
  actions,
});
for (const h of found) state.reported[h.value] = now;
return [{ json: { iocs: total, hits: found.length } }];
