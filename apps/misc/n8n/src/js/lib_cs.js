// ---- CrowdSec LAPI (machine n8n-security): bans the Envoy bouncer enforces ----
// The bouncer guards every route on the main Gateway, including traffic that
// arrives through the Cloudflare tunnel, which the UniFi block never sees.
// LAPI login only succeeds with a crowdsec/* User-Agent (401 otherwise).
const CS_UA = { 'User-Agent': 'crowdsec/n8n-security' };
const csConfigured = () => Boolean(env('CROWDSEC_MACHINE_ID') && env('CROWDSEC_MACHINE_PASSWORD'));
const csToken = async () => {
  const res = await helpers.httpRequest({ method: 'POST', url: `${env('CROWDSEC_LAPI_URL')}/v1/watchers/login`, json: true, timeout: 15000, headers: CS_UA,
    body: { machine_id: env('CROWDSEC_MACHINE_ID'), password: env('CROWDSEC_MACHINE_PASSWORD'), scenarios: [] } });
  if (!res || !res.token) throw new Error('CrowdSec login failed');
  return res.token;
};
const csBan = async (ip, hours, reason) => {
  const token = await csToken();
  const now = new Date().toISOString();
  const scope = 'Ip';
  await helpers.httpRequest({
    method: 'POST', url: `${env('CROWDSEC_LAPI_URL')}/v1/alerts`, json: true, timeout: 15000,
    headers: { ...CS_UA, Authorization: `Bearer ${token}` },
    body: [{
      scenario: 'n8n/manual-block', scenario_hash: '', scenario_version: '', message: reason,
      events_count: 1, start_at: now, stop_at: now, capacity: 0, leakspeed: '0', simulated: false, events: [],
      source: { scope, value: ip },
      decisions: [{ duration: `${hours}h`, origin: 'cscli', scenario: reason, scope, type: 'ban', value: ip }],
    }],
  });
};
const csUnban = async (ip) => {
  const token = await csToken();
  await helpers.httpRequest({ method: 'DELETE', url: `${env('CROWDSEC_LAPI_URL')}/v1/decisions`, qs: { ip }, json: true, timeout: 15000,
    headers: { ...CS_UA, Authorization: `Bearer ${token}` } });
};
// ---- end CrowdSec ----
