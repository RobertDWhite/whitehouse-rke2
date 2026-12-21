// ---- Riffado recordings and the calendar events around them ----
const zone = env('GENERIC_TIMEZONE', 'America/New_York');
// RIFFADO_COOKIE is a signed Better Auth session: renaming has no API key scope.
const riffado = (method, path, body) => helpers.httpRequest({
  method, url: `${env('RIFFADO_URL')}${path}`, json: true, timeout: 30000, body,
  headers: { Cookie: env('RIFFADO_COOKIE') },
});
const recSpan = (rec) => {
  const start = Date.parse(rec.recorded_at);
  return { start, end: start + (rec.duration_ms || 0) };
};
const eventsAround = async (span) => helpers.httpRequest({
  method: 'GET', url: `${env('BRAIN_SYNC_URL')}/events?start=${span.start}&end=${span.end}`, json: true, timeout: 20000,
  headers: { Authorization: `Bearer ${env('BRAIN_EVENTS_TOKEN')}` },
});
// Best match first. Score: how much of the recording the event covers, how
// closely the two spans agree (so a long block around it loses to the meeting
// itself), how close the starts are, whether other people were invited, and
// whether the recording's title (from Plaud or the transcript) shares a word.
const titleWords = (t) => new Set((String(t || '').toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [])
  .filter((w) => !/^(\d+|the|and|for|with|about|from|call|sync|meeting|weekly|daily|team|office|hours|discussion|recording|phone|time)$/.test(w)));
const rankEvents = (span, events, recTitle) => {
  const words = titleWords(recTitle);
  const length = Math.max(span.end - span.start, 1);
  const best = new Map();
  for (const e of events) {
    const overlap = Math.min(span.end, e.end) - Math.max(span.start, e.start);
    if (overlap < Math.min(5 * 60e3, length / 2)) continue;
    // Day-long blocks (offsite, travel) only count when the recording fills them.
    if (e.end - e.start >= 4 * 3600e3 && overlap < (e.end - e.start) / 2) continue;
    const union = Math.max(span.end, e.end) - Math.min(span.start, e.start);
    const startGap = Math.abs(span.start - e.start) / 60e3;
    const score = 0.4 * (overlap / length) + 0.3 * (overlap / union)
      + 0.2 * Math.max(0, 1 - startGap / 30) + (e.others ? 0.1 : 0)
      + ([...titleWords(e.title)].some((w) => words.has(w)) ? 0.25 : 0);
    const key = e.title.toLowerCase();
    if (!best.has(key) || best.get(key).score < score) best.set(key, { ...e, score });
  }
  return [...best.values()].sort((a, b) => b.score - a.score).slice(0, 4);
};
// Clear enough to rename without asking (RECORDING_AUTO_RENAME).
const isStrong = (ranked) => ranked.length > 0 && ranked[0].score >= 0.75
  && (ranked.length === 1 || ranked[0].score - ranked[1].score >= 0.15);
const clock = (ms) => new Date(ms).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: zone });
const recWhen = (span) => `${new Date(span.start).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', timeZone: zone })}, `
  + `${clock(span.start)} – ${clock(span.end)}`;
const eventLine = (e) => `${e.title} (${clock(e.start)} – ${clock(e.end)}, ${e.calendars.join(' + ')})`;
// Like actionUrl, but good for two weeks: naming a recording is not urgent.
const recLink = (id) => {
  const p = { a: 'recname', id, exp: String(Math.floor(Date.now() / 1000) + 14 * 86400) };
  p.sig = signParams(p);
  return `${env('PUBLIC_BASE_URL')}/webhook/recording/name?${Object.entries(p).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&')}`;
};
// Riffado allows 200 characters.
const cleanTitle = (t) => String(t || '').replace(/\s+/g, ' ').trim().slice(0, 200);
// Riffado keeps a transcript's created_at when it transcribes again, so a changed
// text is what tells an automatic re-title from a rename by hand.
const transcriptPrint = async (id) => {
  const { transcription } = await riffado('GET', `/api/recordings/${encodeURIComponent(id)}`);
  return crypto.createHash('sha256').update(String((transcription || {}).text || '')).digest('hex').slice(0, 16);
};
const renameRecording = async (id, title) => {
  const print = await transcriptPrint(id);
  await riffado('PATCH', `/api/recordings/${encodeURIComponent(id)}`, { filename: title });
  const state = $getWorkflowStaticData('global');
  state.recs = state.recs || {};
  state.recs[id] = { title, print };
};
// ---- end Riffado recordings ----
