// ---- Loki queries and batched pushes ----
// Form-encoded POST: the generated Falco classifier is too long for a URL.
const lokiPost = async (path, params) => {
  const body = Object.entries(params).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
  const raw = await helpers.httpRequest({
    method: 'POST', url: `${env('LOKI_URL')}${path}`, timeout: 90000, body,
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
  });
  const res = typeof raw === 'string' ? JSON.parse(raw) : raw;
  return (res && res.data && res.data.result) || [];
};
const lokiRange = (query, startMs, endMs, limit = 5000) => lokiPost('/loki/api/v1/query_range',
  { query, start: `${Math.floor(startMs)}000000`, end: `${Math.floor(endMs)}000000`, limit, direction: 'backward' });
// Instant metric query -> [{ metric, value }]
const lokiInstant = async (query) => (await lokiPost('/loki/api/v1/query', { query }))
  .map((r) => ({ metric: r.metric, value: Number(r.value[1]) }));
// One push with many lines (labels stay low-cardinality).
const lokiPush = async (job, lines, labels = {}) => {
  if (!lines.length) return;
  const now = Date.now();
  try {
    await helpers.httpRequest({
      method: 'POST', url: `${env('LOKI_URL')}/loki/api/v1/push`, json: true, timeout: 20000,
      body: { streams: [{ stream: { job, source: 'n8n', ...labels },
        values: lines.map((line, i) => [`${now}${String(i).padStart(6, '0')}`, line]) }] },
    });
  } catch (error) {
    console.log(`Loki push failed: ${error.message}`);
  }
};
// Observation ledger for the MISP retro-hunt: values seen at the edge, by the
// IPS and in DNS, 150 per line so a 30-day regex search stays cheap.
const ledger = async (kind, source, values) => {
  const uniq = [...new Set(values.filter(Boolean))];
  const lines = [];
  for (let i = 0; i < uniq.length; i += 150) lines.push(`kind=${kind} source=${source} values= ${uniq.slice(i, i + 150).join(' ')} `);
  await lokiPush('n8n_observed', lines, { kind });
};
// Values not yet recorded today (per-workflow static data), so the ledger
// holds each value at most once per day.
const ledgerNew = (state, kind, values) => {
  const day = new Date().toISOString().slice(0, 10);
  if (!state.ledgerSeen || state.ledgerSeen.day !== day) state.ledgerSeen = { day };
  const seenToday = state.ledgerSeen[kind] = state.ledgerSeen[kind] || {};
  const fresh = [];
  for (const v of values) if (v && !seenToday[v]) { seenToday[v] = 1; fresh.push(v); }
  return fresh;
};
// ---- end Loki ----
