//@include lib_common
//@include lib_dt
// POST from the Review page -> train Double Take on this match.
const q = $json.query || {};
const body = $json.body || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
let name = String(body.name || '');
if (name === '__ignore__') return reply(200, 'Ignored. Nothing was trained.');
if (name === '__new__') name = String(body.new_name || '').trim().toLowerCase();
if (!/^[a-z0-9][a-z0-9_-]{0,30}$/.test(name)) return reply(400, 'Names are lowercase letters, digits, - and _.');
const id = Number(q.id);
if (!Number.isInteger(id)) return reply(400, 'Rejected: bad match id');
try {
  await dt('POST', `/train/add/${encodeURIComponent(name)}`, { ids: [id] });
} catch (error) {
  return reply(502, `Double Take refused: ${errText(error)}`);
}
await lokiLog('n8n_faces', `action=train match=${id} camera=${q.cam || ''}`);
return reply(200, `Trained ${name} with this snapshot. Future matches should recognise them.`);
