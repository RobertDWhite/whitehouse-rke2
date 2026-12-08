//@include lib_common
//@include lib_loki
// Group candidates by IP, keep a local sighting history, and drop IPs that are
// blocked, ignored, or were notified within SEC_RENOTIFY_HOURS.
const state = $getWorkflowStaticData('global');
for (const key of ['seen', 'notified', 'ignored', 'blocks']) state[key] = state[key] || {};
const now = Date.now();
const hour = 3600 * 1000;
// Forget sightings and stale entries after 30 days.
for (const [ip, s] of Object.entries(state.seen)) if (now - s.last > 30 * 24 * hour) delete state.seen[ip];
for (const [ip, t] of Object.entries(state.notified)) if (now - t > 30 * 24 * hour) delete state.notified[ip];
for (const [ip, t] of Object.entries(state.ignored)) if (t < now) delete state.ignored[ip];

const groups = {};
for (const { json } of $input.all()) {
  const g = groups[json.ip] || (groups[json.ip] = { ip: json.ip, hits: 0, sources: [], severities: [], details: [], at: json.at });
  g.hits += Number(json.hits) || 1;
  if (!g.sources.includes(json.source)) g.sources.push(json.source);
  if (!g.severities.includes(json.severity)) g.severities.push(json.severity);
  if (g.details.length < 3 && !g.details.includes(json.detail)) g.details.push(json.detail);
  g.at = Math.min(g.at, json.at);
}
const cooldown = Number(env('SEC_RENOTIFY_HOURS', '12')) * hour;
const cap = Number(env('SEC_MAX_NOTIFICATIONS_PER_RUN', '5'));
const out = [];
for (const g of Object.values(groups).sort((a, b) => b.hits - a.hits)) {
  const seen = state.seen[g.ip] || { first: g.at, last: g.at, count: 0 };
  seen.count += g.hits;
  seen.last = Math.max(seen.last, now);
  state.seen[g.ip] = seen;
  if (state.blocks[g.ip] || state.ignored[g.ip]) continue;
  if (state.notified[g.ip] && now - state.notified[g.ip] < cooldown) continue;
  if (out.length >= cap) continue;
  out.push({ json: { ...g, history: { first_seen: new Date(seen.first).toISOString(), events_30d: seen.count } } });
}
await ledger('ip', 'alerts', Object.keys(groups));
return out;
