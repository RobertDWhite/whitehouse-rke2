//@include lib_common
// Every 2 min: send queued episode imports that have been quiet for 90 s.
const state = $getWorkflowStaticData('global');
state.pending = state.pending || {};
const pad = (n) => String(n).padStart(2, '0');
let sent = 0;
for (const [key, entry] of Object.entries(state.pending)) {
  if (Date.now() - entry.at < 90000) continue;
  delete state.pending[key];
  const eps = entry.eps.sort((a, b) => a.s - b.s || a.e - b.e);
  const list = eps.length <= 6
    ? eps.map((e) => `S${pad(e.s)}E${pad(e.e)}${e.t ? ` ${e.t}` : ''}`).join('\n')
    : `${eps.length} episodes: S${pad(eps[0].s)}E${pad(eps[0].e)} to S${pad(eps[eps.length - 1].s)}E${pad(eps[eps.length - 1].e)}`;
  await notify('MEDIA', {
    title: `${entry.upgrade ? 'Upgraded' : 'Now available'}: ${entry.title}`,
    message: [list, eps[0] && eps[0].q].filter(Boolean).join('\n'),
  });
  sent += 1;
}
return [{ json: { sent } }];
