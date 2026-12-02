//@include lib_common
// Every 15 minutes: qBittorrent (NAS) torrents that have been stalled or
// errored for QBIT_STALL_HOURS. One notice per torrent per stall; a
// recovery line when one starts moving again. A torrent that is still
// stuck after QBIT_RENOTIFY_HOURS is reported again in the next batch.
const base = env('QBIT_URL', 'http://10.100.1.20:8080').replace(/\/$/, '');
const stallMs = Number(env('QBIT_STALL_HOURS', '6')) * 3600e3;
const renotifyMs = Number(env('QBIT_RENOTIFY_HOURS', '24')) * 3600e3;
const torrents = await helpers.httpRequest({
  method: 'GET', url: `${base}/api/v2/torrents/info`, json: true, timeout: 20000,
  headers: { Authorization: `Bearer ${env('QBIT_KEY')}` },
});
// missingFiles is normal here: FileBot moves finished downloads out of
// /media-complete, leaving the seed without data.
const stuckStates = new Set(['stalledDL', 'error', 'metaDL']);
const state = $getWorkflowStaticData('global');
const seen = state.seen || {};
const next = {};
const now = Date.now();
const alert = [];
const recovered = [];
const gb = (b) => (b / 1e9).toFixed(1);
for (const t of torrents) {
  if (!stuckStates.has(t.state)) {
    if (seen[t.hash] && seen[t.hash].notified) recovered.push(t.name);
    continue;
  }
  const entry = seen[t.hash] || { since: now };
  next[t.hash] = entry;
  if (now - entry.since < stallMs) continue;
  if (entry.notified && now - entry.notified < renotifyMs) continue;
  entry.notified = now;
  const hours = Math.round((now - entry.since) / 3600e3);
  const what = t.state === 'stalledDL' ? 'stalled' : t.state === 'metaDL' ? 'no metadata' : t.state;
  alert.push(`• ${t.name} (${t.category || 'no category'}): ${what} ${hours}h, ${Math.round(t.progress * 100)}% of ${gb(t.size || t.total_size || 0)} GB, ${t.num_seeds} seeds`);
}
state.seen = next;
if (!alert.length && !recovered.length) return [{ json: { stuck: Object.keys(next).length } }];
const lines = [];
if (alert.length) lines.push(`${alert.length} torrent${alert.length === 1 ? '' : 's'} stuck for ${env('QBIT_STALL_HOURS', '6')}h or more:`, ...alert.slice(0, 20));
if (alert.length > 20) lines.push(`and ${alert.length - 20} more`);
if (recovered.length) lines.push(`Moving again: ${recovered.slice(0, 10).join(', ')}`);
await notify('MEDIA', { title: 'qBittorrent', message: lines.join('\n').slice(0, 3800), click: env('QBIT_PUBLIC_URL', base) });
return [{ json: { alerted: alert.length, recovered: recovered.length } }];
