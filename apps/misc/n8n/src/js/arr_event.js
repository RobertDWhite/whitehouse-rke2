//@include lib_common
// Radarr / Sonarr "On Import" webhook (Basic auth n8n:INBOUND_TOKEN_ARR).
// Movies notify at once; episodes are queued and sent per series by the
// flush schedule, so a season pack is one message.
const auth = ($json.headers || {}).authorization || '';
const expected = `Basic ${Buffer.from(`n8n:${env('INBOUND_TOKEN_ARR')}`).toString('base64')}`;
if (!env('INBOUND_TOKEN_ARR') || !safeEqual(auth, expected)) return [{ json: { rejected: 'auth' } }];
const b = $json.body || {};
const state = $getWorkflowStaticData('global');
state.pending = state.pending || {};
const quality = (f) => (f && f.quality) || '';
if (b.eventType === 'Test') {
  await notify('MEDIA', { title: `${b.instanceName || 'Arr'} webhook test`, message: 'n8n received the test event.' });
  return [{ json: { test: true } }];
}
if (b.eventType !== 'Download') return [{ json: { ignored: b.eventType } }];
if (b.movie) {
  const m = b.movie;
  await notify('MEDIA', {
    title: `${b.isUpgrade ? 'Upgraded' : 'Now available'}: ${m.title}${m.year ? ` (${m.year})` : ''}`,
    message: [quality(b.movieFile), b.downloadClient ? `via ${b.downloadClient}` : ''].filter(Boolean).join(' · '),
  });
  return [{ json: { movie: m.title } }];
}
if (b.series) {
  const key = String(b.series.id || b.series.title);
  const entry = state.pending[key] || { title: b.series.title, year: b.series.year, eps: [], upgrade: false, at: Date.now() };
  for (const e of b.episodes || []) {
    entry.eps.push({ s: e.seasonNumber, e: e.episodeNumber, t: e.title, q: quality(b.episodeFile) });
  }
  entry.upgrade = entry.upgrade || Boolean(b.isUpgrade);
  entry.at = Date.now();
  state.pending[key] = entry;
  return [{ json: { queued: entry.eps.length } }];
}
return [{ json: { ignored: 'unknown payload' } }];
