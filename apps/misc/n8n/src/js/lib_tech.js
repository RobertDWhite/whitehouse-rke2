// ---- Technitium: per-pod admin session (each pod keeps its own query log) ----
const TECH_PODS = [0, 1, 2, 3];
const techBase = (i) => `http://technitium-web-${i}.technitium.svc.cluster.local:5380`;
const techLogin = async (i) => {
  // POST body, not query string, so the password never appears in a URL.
  const body = `user=${encodeURIComponent(env('TECHNITIUM_ADMIN_USER', 'admin'))}&pass=${encodeURIComponent(env('TECHNITIUM_ADMIN_PASSWORD'))}&includeInfo=false`;
  const raw = await helpers.httpRequest({
    method: 'POST', url: `${techBase(i)}/api/user/login`, timeout: 20000, body,
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  });
  const res = typeof raw === 'string' ? JSON.parse(raw) : raw;
  if (!res || res.status !== 'ok' || !res.token) throw new Error(`technitium-${i} login: ${(res && res.errorMessage) || 'failed'}`);
  return res.token;
};
const techLogout = (i, token) => helpers.httpRequest({ url: `${techBase(i)}/api/user/logout`, qs: { token }, json: true, timeout: 10000 }).catch(() => null);
const techApi = async (i, token, path, qs = {}) => {
  const res = await helpers.httpRequest({ url: `${techBase(i)}${path}`, qs: { token, ...qs }, json: true, timeout: 60000 });
  if (!res || res.status !== 'ok') throw new Error(`technitium-${i} ${path}: ${(res && res.errorMessage) || 'error'}`);
  return res.response || {};
};
// ---- end Technitium ----
