//@include lib_common
//@include lib_rec
// Every 5 minutes: transcribed recordings n8n has not looked at yet -> the
// calendar events that overlap them -> one message each in the Brain room with
// a link to pick the name. Also puts a chosen name back when Riffado's
// automatic title replaces it after a re-transcription. Quiet before 7:00.
const now = Date.now();
if (Number(new Date(now).toLocaleString('en-US', { hour: 'numeric', hourCycle: 'h23', timeZone: zone })) < 7) {
  return [{ json: { quiet: true } }];
}
const state = $getWorkflowStaticData('global');
state.recs = state.recs || {};
let list;
try {
  list = (await riffado('GET', '/api/v1/recordings?limit=100')).data || [];
} catch (error) {
  // Riffado restarts are routine; a refused login needs a person. Say it once.
  const status = Number(error.httpCode || error.statusCode || (error.response || {}).status);
  if (status !== 401 && status !== 403) throw error;
  if (!state.loginReported) {
    await notify('BRAIN', { title: '🎙️ Recording names', message: 'Riffado no longer accepts the n8n session, so recordings are not being named. Renew RIFFADO_COOKIE (apps/misc/n8n/README.md).' });
    state.loginReported = true;
  }
  return [{ json: { login: false } }];
}
state.loginReported = false;

let suggested = 0;
let renamed = 0;
for (const rec of list) {
  const known = state.recs[rec.id];
  if (known) {
    if (known.title && rec.title !== known.title) {
      // The title follows the transcript by a few seconds; let it settle.
      if (now - Date.parse(rec.updated_at) < 3 * 60e3) continue;
      if (await transcriptPrint(rec.id) !== known.print) {
        await renameRecording(rec.id, known.title);
        renamed += 1;
      } else {
        state.recs[rec.id] = { done: true }; // renamed by hand in Riffado: leave it
      }
    }
    continue;
  }
  if (now - Date.parse(rec.created_at) > Number(env('RECORDING_LOOKBACK_DAYS', '14')) * 86400e3) continue;
  if (!rec.has_transcription || now - Date.parse(rec.updated_at) < 3 * 60e3) continue;
  if (suggested >= 5) break;
  const span = recSpan(rec);
  const { read_at: readAt, events } = await eventsAround(span);
  if (readAt < span.end) continue; // the calendar was last read before this ended
  const ranked = rankEvents(span, events, rec.title);
  if (!ranked.length || ranked.some((e) => cleanTitle(e.title) === rec.title)) {
    state.recs[rec.id] = { done: true };
    continue;
  }
  const link = {
    action: 'view', // stays in the Brain room; 'http' would go to Actions
    url: recLink(rec.id),
  };
  if (env('RECORDING_AUTO_RENAME') === 'true' && isStrong(ranked)) {
    const title = cleanTitle(ranked[0].title);
    await renameRecording(rec.id, title);
    renamed += 1;
    await notify('BRAIN', {
      title: `🎙️ Recording named: ${title}`,
      message: `${recWhen(span)}\nWas: ${rec.title}`,
      actions: [{ ...link, label: 'Change name' }],
    });
  } else {
    await notify('BRAIN', {
      title: `🎙️ ${rec.title}`,
      message: [recWhen(span), isStrong(ranked) ? 'Looks like:' : 'Could be:', ...ranked.slice(0, 3).map((e) => `• ${eventLine(e)}`)].join('\n'),
      actions: [{ ...link, label: 'Choose name' }],
    });
    state.recs[rec.id] = { done: true };
  }
  suggested += 1;
}
// Forget recordings that are no longer listed.
const listed = new Set(list.map((r) => r.id));
state.recs = Object.fromEntries(Object.entries(state.recs).filter(([id]) => listed.has(id)));
return [{ json: { recordings: list.length, suggested, renamed } }];
