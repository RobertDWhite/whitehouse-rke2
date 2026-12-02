//@include lib_common
// Post the assessment to Matrix with signed Block / Ignore links.
const state = $getWorkflowStaticData('global');
state.notified = state.notified || {};
const a = $json.assessment;
const w = $json.rdap || {};
const m = $json.misp || {};
const y = $json.yeti || {};
const io = $json.intelowl || {};
const intel = [
  m.error ? 'MISP: error' : m.skipped ? null : `MISP: ${m.attributes || 0} hit(s)${(m.tags || []).length ? ` [${m.tags.slice(0, 4).join(', ')}]` : ''}`,
  y.error ? 'Yeti: error' : y.skipped ? null : `Yeti: ${y.observables || 0}`,
  io.error ? 'IntelOwl: error' : io.reports ? `IntelOwl: ${io.reports.length} report(s)` : io.status ? `IntelOwl: ${io.status}` : null,
].filter(Boolean).join(' · ') || null;
const lines = [
  a.summary,
  '',
  `Alerts: ${$json.hits} from ${$json.sources.join(', ')} (${$json.severities.join('/')})`,
  `Seen since ${$json.history.first_seen.slice(0, 10)}, ${$json.history.events_30d} event(s) in 30 days`,
  `Whois: ${w.error ? 'lookup failed' : [w.org || w.network, w.country, w.range].filter(Boolean).join(' · ') || 'no data'}`,
  intel,
  `Model: ${a.recommendation} (${a.confidence} confidence, ${a.model})`,
];
const ignoreDays = env('SEC_IGNORE_DAYS', '7');
const blockDays = env('SEC_BLOCK_DAYS', '30');
await notify('SECURITY', {
  title: `${$json.ip}: ${a.recommendation} suggested`,
  message: lines.filter((l) => l !== null && l !== undefined).join('\n').slice(0, 3500),
  priority: a.recommendation === 'block' ? 4 : a.recommendation === 'watch' ? 3 : 2,
  tags: [a.recommendation === 'block' ? 'no_entry' : 'shield'],
  click: 'https://grafana.internal.white.fm/d/security-soc/security-soc',
  actions: [
    { action: 'http', label: `Block ${blockDays}d`,
      url: actionUrl('security/decision', { a: 'block', ip: $json.ip }) },
    { action: 'http', label: `Ignore ${ignoreDays}d`,
      url: actionUrl('security/decision', { a: 'ignore', ip: $json.ip }) },
  ],
});
state.notified[$json.ip] = Date.now();
return { json: { ip: $json.ip, notified: true, recommendation: a.recommendation } };
