//@include lib_common
//@include lib_rec
// GET on a "Choose name" link: one button per matching calendar event, a field
// for any other name, and Keep. Nothing changes until a button is pressed (POST).
const q = $json.query || {};
const problem = verifySigned(q);
if (problem || q.a !== 'recname' || !/^[\w-]{1,64}$/.test(q.id || '')) {
  const why = problem || 'bad link';
  return { json: { status: 403, message: why, html: page('Link not valid', `Rejected: ${why}.`) } };
}
let rec;
let ranked = [];
let note = '';
try {
  const res = await riffado('GET', `/api/v1/recordings/${encodeURIComponent(q.id)}`);
  rec = res.data || res;
} catch (error) {
  return { json: { status: 502, message: 'riffado', html: page('Recording unavailable', `Riffado: ${errText(error)}`) } };
}
const span = recSpan(rec);
try {
  ranked = rankEvents(span, (await eventsAround(span)).events, rec.title);
} catch (error) {
  note = `<p>Calendar unavailable: ${escHtml(errText(error))}</p>`;
}
const query = Object.entries(q).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
const btn = 'style="margin:.25rem 0;background:#1565c0;display:block;width:100%;text-align:left"';
const buttons = ranked.map((e) => `<button type="submit" name="pick" value="${escHtml(cleanTitle(e.title))}" ${btn}>${escHtml(e.title)}<br>
<small>${escHtml(`${clock(e.start)} – ${clock(e.end)}, ${e.calendars.join(' + ')}`)}</small></button>`).join('');
// Separate forms: Enter in the text field must submit that field, not the first event.
const action = `<form method="post" action="?${escHtml(query)}">`;
const form = `<p>${escHtml(recWhen(span))}</p>${note}${action}${buttons || '<p>No calendar event overlaps this recording.</p>'}</form>
${action}<p><input name="custom" maxlength="200" value="${escHtml(rec.title)}" style="font:inherit;padding:.6rem;width:100%;box-sizing:border-box"></p>
<p><button type="submit" name="pick" value="__custom__" style="background:#1565c0">Use this name</button></p></form>
${action}<button type="submit" name="pick" value="__keep__" style="background:#555">Keep the current name</button></form>`;
return { json: { status: 200, message: 'choose', html: page('Name this recording', `Now: ${rec.title}`, form) } };
