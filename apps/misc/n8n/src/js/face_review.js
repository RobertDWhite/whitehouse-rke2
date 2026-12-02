//@include lib_common
//@include lib_dt
// GET on a Review link: the snapshot (face boxed) and one button per known
// person, plus a new-name field and Ignore. Nothing changes until a button is
// pressed (POST).
const q = $json.query || {};
const problem = verifySigned(q);
if (problem || q.a !== 'face' || !/^[\w.-]+\.jpe?g$/i.test(q.f || '')) {
  const why = problem || 'bad link';
  return { json: { status: 403, message: why, html: page('Link not valid', `Rejected: ${why}.`) } };
}
const names = new Set();
for (let p = 1; p <= 20; p += 1) {
  const res = await dt('GET', `/train?page=${p}`);
  for (const f of res.files || []) names.add(f.name);
  if (!res.files || res.files.length < (res.limit || 50)) break;
}
let img = '';
try {
  const buf = await dt('GET', `/storage/matches/${encodeURIComponent(q.f)}?box=true`, undefined, { json: false, encoding: 'arraybuffer' });
  img = `<img alt="snapshot" style="width:100%;border-radius:.5rem" src="data:image/jpeg;base64,${Buffer.from(buf).toString('base64')}">`;
} catch (error) {
  img = `<p>Snapshot unavailable: ${escHtml(errText(error))}</p>`;
}
const query = Object.entries(q).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
const btn = 'style="margin:.25rem;background:#1565c0"';
const buttons = [...names].sort().map((n) => `<button type="submit" name="name" value="${escHtml(n)}" ${btn}>${escHtml(n)}</button>`).join('');
const form = `${img}<form method="post" action="?${escHtml(query)}">
<p>${buttons || 'No trained people yet.'}</p>
<p><input name="new_name" placeholder="New person (lowercase)" pattern="[a-z0-9][a-z0-9_-]{0,30}" style="font:inherit;padding:.6rem;width:60%">
<button type="submit" name="name" value="__new__" ${btn}>Add</button></p>
<p><button type="submit" name="name" value="__ignore__" style="background:#555">Not a face / ignore</button></p></form>`;
return { json: { status: 200, message: 'review', html: page(`Who is at the ${cameraName(q.cam)}?`, 'Pick the person in this snapshot. Double Take adds the snapshot to their training set.', form) } };
