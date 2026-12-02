//@include lib_common
//@include lib_ha
// Every 10 minutes: read Home Assistant's Mail and Packages sensors (that
// integration owns the mailbox login) and post changes to the delivery room:
// out for delivery, delivered (with the doorbell's last package detection),
// exceptions, and the day's USPS Informed Delivery mail count.
// Mail and Packages counts today's emails, so counts fall back to 0 at
// midnight; only increases are announced.
const room = env('DELIVERY_ROOM', 'PROTECT');
const prefix = env('MAIL_PACKAGES_PREFIX', '');
const doorbell = env('DELIVERY_DOORBELL_EVENT', '');
const states = await ha('GET', '/api/states');
const re = new RegExp(`^sensor\\.${prefix || '.+?'}_mail_(.+)_(delivering|delivered|exception)$`);
const label = (c) => ({ usps: 'USPS', ups: 'UPS', fedex: 'FedEx', dhl: 'DHL', amazon: 'Amazon', home_depot: 'Home Depot',
  royal_mail: 'Royal Mail', etsy: 'Etsy', shopify: 'Shopify' }[c] || c.replace(/_/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase()));
const now = {};
let mail = null;
let doorbellAt = null;
for (const s of states) {
  const m = s.entity_id.match(re);
  if (m) {
    const carrier = m[1].replace(/_packages$/, '');
    // "packages_delivered" etc. are the all-carrier totals.
    if (carrier === 'packages' || carrier === '') continue;
    const n = Number(s.state);
    if (Number.isFinite(n)) now[`${carrier}:${m[2]}`] = n;
  } else if (/^sensor\..+_mail_usps_mail$/.test(s.entity_id) && (!prefix || s.entity_id.startsWith(`sensor.${prefix}_mail_`))) {
    mail = Number(s.state);
  } else if (doorbell ? s.entity_id === doorbell : /^event\..*doorbell.*_package$/.test(s.entity_id)) {
    const t = Date.parse(s.state);
    if (Number.isFinite(t) && (!doorbellAt || t > doorbellAt)) doorbellAt = t;
  }
}
const state = $getWorkflowStaticData('global');
const first = !state.counts;
const before = state.counts || {};
state.counts = now;
const today = new Date().toLocaleDateString('en-CA', { timeZone: env('GENERIC_TIMEZONE', 'America/New_York') });
if (first) {
  state.mailDay = today;
  state.mailCount = mail ?? 0;
  return [{ json: { baseline: true, sensors: Object.keys(now).length } }];
}
const time = (t) => new Date(t).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: env('GENERIC_TIMEZONE', 'America/New_York') });
const lines = [];
const sorted = Object.keys(now).sort();
for (const kind of ['exception', 'delivering', 'delivered']) {
  for (const key of sorted.filter((k) => k.endsWith(`:${kind}`))) {
    const add = now[key] - (before[key] || 0);
    if (add <= 0) continue;
    const name = label(key.split(':')[0]);
    const n = add > 1 ? ` (${add})` : '';
    if (kind === 'exception') lines.push(`⚠️ ${name}: delivery exception${n}`);
    else if (kind === 'delivering') lines.push(`🚚 ${name}: out for delivery${n}`);
    else {
      const seen = doorbellAt && Date.now() - doorbellAt < 3 * 3600e3 ? ` (doorbell saw a package at ${time(doorbellAt)})` : '';
      lines.push(`📦 ${name}: delivered${n}${seen}`);
    }
  }
}
if (mail !== null) {
  if (state.mailDay !== today) { state.mailDay = today; state.mailCount = 0; }
  if (mail > (state.mailCount || 0)) {
    lines.push(`✉️ USPS Informed Delivery: ${mail} piece${mail === 1 ? '' : 's'} of mail today`);
  }
  state.mailCount = Math.max(state.mailCount || 0, mail);
}
if (!lines.length) return [{ json: { changes: 0 } }];
await notify(room, { title: 'Deliveries', message: lines.join('\n'), click: env('HA_URL') });
return [{ json: { changes: lines.length } }];
