//@include lib_common
//@include lib_rec
// POST from the "Choose name" page -> rename the recording in Riffado.
// brain-sync picks the new name up on its next run.
const q = $json.query || {};
const body = $json.body || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem || q.a !== 'recname' || !/^[\w-]{1,64}$/.test(q.id || '')) return reply(403, `Rejected: ${problem || 'bad link'}`);
if (body.pick === '__keep__') return reply(200, 'Kept the current name.');
const title = cleanTitle(body.pick === '__custom__' ? body.custom : body.pick);
if (!title) return reply(400, 'The name is empty.');
try {
  await renameRecording(q.id, title);
} catch (error) {
  return reply(502, `Riffado refused: ${errText(error)}`);
}
await lokiLog('n8n_recordings', `action=rename recording=${q.id}`);
return reply(200, `Renamed to "${title}".`);
