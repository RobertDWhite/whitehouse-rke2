//@include lib_common
//@include lib_ha
// Every 10 minutes: read the deliveries app (apps/home/deliveries), which keeps
// one record per tracking number from the carriers' own mail and Amazon, and post changes
// to the delivery room: due today, delivered (with the doorbell's last package
// detection), exceptions, the day's USPS mail count, and carriers that stopped
// being readable. Quiet before 7:00.
const room = env('DELIVERY_ROOM', 'PROTECT');
const doorbell = env('DELIVERY_DOORBELL_EVENT', '');
const zone = env('GENERIC_TIMEZONE', 'America/New_York');
const now = new Date();
if (Number(now.toLocaleString('en-US', { hour: 'numeric', hourCycle: 'h23', timeZone: zone })) < 7) {
  return [{ json: { quiet: true } }];
}
const data = await helpers.httpRequest({ method: 'GET', url: `${env('DELIVERIES_URL')}/api/packages`, json: true, timeout: 20000 });
const today = now.toLocaleDateString('en-CA', { timeZone: zone });
const state = $getWorkflowStaticData('global');
const first = !state.announced;
const announced = state.announced || {};
const lines = [];

// A problem must be there on two checks in a row, so a restart stays quiet.
const problems = data.problems || [];
const known = state.problems || [];
const pending = state.pendingProblems || [];
const confirmed = problems.filter((p) => known.includes(p) || pending.includes(p));
if (!first) for (const p of confirmed.filter((x) => !known.includes(x))) lines.push(`⚠️ Delivery tracking: ${p}`);
state.problems = first ? problems : confirmed;
state.pendingProblems = problems;

if (data.fresh) {
  const carriers = { usps: 'USPS', fedex: 'FedEx', ups: 'UPS', amazon: 'Amazon' };
  const inbound = data.packages.filter((p) => p.direction === 'inbound');
  // "due today" may be announced again on a later day if a package slips.
  const key = (p) => (p.status === 'today' ? `today:${today}` : p.status);
  // Only today's deliveries: Amazon reports older ones when it first lists a package.
  const deliveredToday = (p) => p.status !== 'delivered' || new Date(p.at).toLocaleDateString('en-CA', { timeZone: zone }) === today;
  const fresh = inbound.filter((p) => ['today', 'delivered', 'exception'].includes(p.status) && deliveredToday(p) && announced[p.number] !== key(p));
  let seen = '';
  if (!first && doorbell && fresh.some((p) => p.status === 'delivered')) {
    try {
      const at = Date.parse((await ha('GET', `/api/states/${doorbell}`)).state);
      if (Date.now() - at < 3 * 3600e3) {
        seen = ` (doorbell saw a package at ${new Date(at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: zone })})`;
      }
    } catch (error) {
      console.log(`doorbell state unavailable: ${errText(error)}`);
    }
  }
  const icon = { exception: '⚠️', today: '🚚', delivered: '📦' };
  const words = { exception: 'needs attention', today: 'due today', delivered: 'delivered' };
  for (const status of ['exception', 'today', 'delivered']) {
    for (const p of fresh.filter((x) => x.status === status)) {
      const name = `${carriers[p.carrier]}${p.sender ? ` from ${p.sender}` : ` …${p.number.slice(-4)}`}`;
      const extra = [p.window, p.note].filter(Boolean).join(', ');
      if (!first) lines.push(`${icon[status]} ${name}: ${words[status]}${extra ? `, ${extra}` : ''}${status === 'delivered' ? seen : ''}`);
      announced[p.number] = key(p);
    }
  }
  // Forget packages the app no longer lists.
  const listed = new Set(data.packages.map((p) => p.number));
  state.announced = Object.fromEntries(Object.entries(announced).filter(([n]) => listed.has(n)));

  const mail = ((data.sources || {}).usps || {}).mail_today;
  if (mail && state.mailDay !== today) {
    if (!first) lines.push(`✉️ USPS: ${mail} piece${mail === 1 ? '' : 's'} of mail today`);
    state.mailDay = today;
  }
}
if (!lines.length) return [{ json: { baseline: first, changes: 0 } }];
await notify(room, { title: 'Deliveries', message: lines.join('\n'), click: env('DELIVERIES_PUBLIC_URL') });
return [{ json: { changes: lines.length } }];
