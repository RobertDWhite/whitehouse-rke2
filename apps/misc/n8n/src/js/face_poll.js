//@include lib_common
//@include lib_dt
//@include lib_ha
// Every 2 min: new Double Take matches.
//  - a face that passed the size checks but matched nobody -> Protect room,
//    with a Review link (pick who it is, and Double Take trains on it)
//  - a known face while every person.* in Home Assistant is away -> Protect room
const state = $getWorkflowStaticData('global');
state.lastCamNotify = state.lastCamNotify || {};
state.lastAway = state.lastAway || {};
const res = await dt('GET', '/match?page=1');
const matches = (res.matches || []).slice().sort((a, b) => a.id - b.id);
if (state.lastId === undefined) {
  state.lastId = matches.length ? matches[matches.length - 1].id : 0;
  return [{ json: { initialised: state.lastId } }];
}
const fresh = matches.filter((m) => m.id > state.lastId);
if (!fresh.length) return [{ json: { fresh: 0 } }];
state.lastId = fresh[fresh.length - 1].id;
const now = Date.now();
const cooldown = Number(env('FACE_COOLDOWN_MINUTES', '10')) * 60000;
let notified = 0;
let everyoneAway = null;
const awayCheck = async () => {
  if (everyoneAway !== null) return everyoneAway;
  try {
    const states = await ha('GET', '/api/states');
    const people = states.filter((s) => s.entity_id.startsWith('person.'));
    everyoneAway = people.length > 0 && people.every((p) => p.state !== 'home');
  } catch (error) {
    console.log(`HA presence check failed: ${errText(error)}`);
    everyoneAway = false;
  }
  return everyoneAway;
};
// Best unknown face per camera in this batch.
const unknownByCam = {};
for (const m of fresh) {
  const results = faceResults(m);
  for (const r of results.filter((x) => !x.match && !(x.checks || []).length)) {
    const area = r.box ? r.box.width * r.box.height : 0;
    const best = unknownByCam[m.camera];
    if (!best || area > best.area) unknownByCam[m.camera] = { m, r, area };
  }
  if (env('FACE_AWAY_ALERT', 'true') === 'true') {
    for (const r of results.filter((x) => x.match)) {
      const key = `${r.name}@${m.camera}`;
      if (now - (state.lastAway[key] || 0) < 30 * 60000) continue;
      if (!(await awayCheck())) continue;
      state.lastAway[key] = now;
      await notify('PROTECT', {
        title: `${r.name} at the ${cameraName(m.camera)} while nobody is home`,
        message: `Double Take matched ${r.name} (${Math.round(r.confidence)}%) at ${new Date(m.createdAt).toLocaleTimeString('en-US', { timeZone: env('GENERIC_TIMEZONE', 'America/New_York') })}. Every person in Home Assistant is away.`,
        actions: [{ action: 'http', label: 'Review', url: actionUrl('face/review', { a: 'face', id: String(m.id), f: m.file.filename, cam: m.camera }) }],
      });
      notified += 1;
    }
  }
}
for (const [cam, { m, r }] of Object.entries(unknownByCam)) {
  if (now - (state.lastCamNotify[cam] || 0) < cooldown) continue;
  state.lastCamNotify[cam] = now;
  const when = new Date(m.createdAt).toLocaleTimeString('en-US', { timeZone: env('GENERIC_TIMEZONE', 'America/New_York') });
  await notify('PROTECT', {
    title: `Unknown face at the ${cameraName(cam)}`,
    message: `${when}. Closest match: ${r.name || 'none'} (${Math.round(r.confidence || 0)}%, below the match threshold). Open Review to say who it is; Double Take trains on the answer.`,
    actions: [{ action: 'http', label: 'Review', url: actionUrl('face/review', { a: 'face', id: String(m.id), f: m.file.filename, cam }) }],
  });
  notified += 1;
}
return [{ json: { fresh: fresh.length, notified } }];
