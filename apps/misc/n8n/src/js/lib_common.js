// ---- shared helpers (copied into each Code node that needs them) ----
const crypto = require('crypto');
const helpers = this.helpers;
const env = (key, fallback = '') => {
  const value = $env[key];
  return value === undefined || value === null || value === '' ? fallback : String(value);
};
const safeEqual = (a, b) => {
  const x = Buffer.from(String(a || ''));
  const y = Buffer.from(String(b || ''));
  return x.length === y.length && x.length > 0 && crypto.timingSafeEqual(x, y);
};
const bearerOk = (headers, token) =>
  Boolean(token) && safeEqual((headers || {}).authorization, `Bearer ${token}`);
const canonical = (params) =>
  Object.keys(params).filter((k) => k !== 'sig').sort().map((k) => `${k}=${params[k]}`).join('&');
const signParams = (params) =>
  crypto.createHmac('sha256', env('ACTION_SIGNING_KEY')).update(canonical(params)).digest('hex');
// Signed, expiring link for a phone notification button.
const actionUrl = (path, params) => {
  const ttl = Number(env('ACTION_LINK_TTL_HOURS', '48')) * 3600;
  const signed = { ...params, exp: String(Math.floor(Date.now() / 1000) + ttl) };
  signed.sig = signParams(signed);
  // URLSearchParams is not available in the Code node sandbox.
  const query = Object.entries(signed).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
  return `${env('PUBLIC_BASE_URL')}/webhook/${path}?${query}`;
};
const verifySigned = (query) => {
  const q = { ...(query || {}) };
  if (!env('ACTION_SIGNING_KEY')) return 'signing key not configured';
  if (!q.sig || !safeEqual(q.sig, signParams(q))) return 'bad signature';
  if (!(Number(q.exp) > Date.now() / 1000)) return 'link expired';
  return null;
};
const escHtml = (t) => String(t === undefined || t === null ? '' : t)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
// Post to the Matrix room behind MATRIX_WEBHOOK_<ROOM> (hookshot generic
// webhook). Buttons become links; "http" actions open a confirmation page
// (GET) that performs the action only when its button is pressed (POST), so
// link previews cannot trigger anything. Also posts to ntfy when
// NOTIFY_NTFY=true and NTFY_TOPIC_<ROOM> is set.
const ROOM_LABEL = { SECURITY: '🛡️ Security', MEDIA: '🎬 Media', PROTECT: '🏠 Protect', SERVER: '🖥️ Server' };
const notify = async (room, message) => {
  const actions = message.actions || [];
  // Decisions go to the Actions room: anything with a signed action link
  // (action 'http'; plain 'view' links don't count) and the result of acting
  // on one (outcome: true). The title says which topic room it belongs to.
  // Without MATRIX_WEBHOOK_ACTIONS everything stays in its topic room.
  if ((message.outcome || actions.some((a) => a.action === 'http')) && env('MATRIX_WEBHOOK_ACTIONS') && room !== 'ACTIONS') {
    message = { ...message, title: `${ROOM_LABEL[room] || room} · ${message.title}` };
    room = 'ACTIONS';
  }
  const links = [...actions.map((a) => ({ label: a.label, url: a.url })),
    ...(message.click ? [{ label: 'Dashboard', url: message.click }] : [])];
  const url = env(`MATRIX_WEBHOOK_${room}`);
  if (url) {
    const text = [message.title, message.message, ...links.map((l) => `${l.label}: ${l.url}`)]
      .filter(Boolean).join('\n');
    const html = [
      `<b>${escHtml(message.title)}</b>`,
      escHtml(message.message || '').replace(/\n/g, '<br>'),
      links.length ? links.map((l) => `<a href="${escHtml(l.url)}">${escHtml(l.label)}</a>`).join(' &nbsp;·&nbsp; ') : '',
    ].filter(Boolean).join('<br>');
    await helpers.httpRequest({ method: 'POST', url, json: true, timeout: 15000, body: { text, html } });
  }
  const topic = env(`NTFY_TOPIC_${room}`);
  if (env('NOTIFY_NTFY') === 'true' && topic) {
    await helpers.httpRequest({
      method: 'POST', url: env('NTFY_URL'), json: true, timeout: 15000,
      body: { topic, ...message, message: message.message, actions: actions.map((a) => ({ method: 'POST', clear: true, ...a })) },
    });
  }
  if (!url && !(env('NOTIFY_NTFY') === 'true' && topic)) throw new Error(`no notification target for ${room}`);
};
// HTML page for the phone/browser after a button link.
const page = (title, body, form) => `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>${escHtml(title)}</title>
<style>body{font:16px system-ui,sans-serif;max-width:32rem;margin:2rem auto;padding:0 1rem;color:#222;background:#fafafa}
@media(prefers-color-scheme:dark){body{color:#eee;background:#151515}}
button{font:inherit;padding:.7rem 1.4rem;border:0;border-radius:.5rem;background:#c62828;color:#fff}</style></head>
<body><h2>${escHtml(title)}</h2><p>${escHtml(body)}</p>${form || ''}</body></html>`;
const lokiLog = async (job, line) => {
  try {
    await helpers.httpRequest({
      method: 'POST', url: `${env('LOKI_URL')}/loki/api/v1/push`, json: true, timeout: 10000,
      body: { streams: [{ stream: { job, source: 'n8n' }, values: [[`${Date.now()}000000`, line]] }] },
    });
  } catch (error) {
    console.log(`Loki push failed: ${error.message}`);
  }
};
const errText = (error) => String((error && error.message) || error).slice(0, 300);
// ---- end shared helpers ----
