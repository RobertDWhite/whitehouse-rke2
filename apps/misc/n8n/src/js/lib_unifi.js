// ---- UniFi client: pinned TLS, session cookie + CSRF ----
const https = require('https');
const unifiConfigured = () =>
  Boolean(env('UNIFI_USERNAME') && env('UNIFI_PASSWORD') && env('UNIFI_BLOCK_GROUP_ID'));
const unifiClient = () => {
  // URL is not available in the Code node sandbox; parse https://host[:port].
  const parsed = env('UNIFI_URL').match(/^https:\/\/([^/:]+)(?::(\d+))?\/?$/);
  const pin = env('UNIFI_TLS_SHA256').toLowerCase();
  if (!parsed || !/^[0-9a-f]{64}$/.test(pin)) throw new Error('UniFi HTTPS URL and certificate pin required');
  const base = { hostname: parsed[1], port: parsed[2] ? Number(parsed[2]) : 443 };
  const session = { cookie: '', csrf: '' };
  const request = (method, path, body) => new Promise((resolve, reject) => {
    const payload = body === undefined ? '' : JSON.stringify(body);
    const headers = { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload) };
    if (session.cookie) headers.Cookie = session.cookie;
    if (session.csrf) headers['X-CSRF-Token'] = session.csrf;
    const req = https.request({
      host: base.hostname, port: base.port, method, path, headers,
      agent: false, rejectUnauthorized: false, timeout: 15000,
    }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const cookies = res.headers['set-cookie'] || [];
        if (cookies.length) session.cookie = cookies.map((c) => c.split(';')[0]).join('; ');
        const csrf = res.headers['x-updated-csrf-token'] || res.headers['x-csrf-token'];
        if (csrf) session.csrf = csrf;
        const text = Buffer.concat(chunks).toString();
        let json = null;
        try { json = text ? JSON.parse(text) : null; } catch (e) { json = null; }
        if (res.statusCode < 200 || res.statusCode >= 300) {
          reject(new Error(`UniFi ${method} ${path} returned HTTP ${res.statusCode}`));
        } else {
          resolve(json);
        }
      });
    });
    req.on('timeout', () => req.destroy(new Error('UniFi request timed out')));
    req.on('error', reject);
    // Send nothing (credentials included) until the certificate matches the pin.
    req.on('socket', (socket) => socket.once('secureConnect', () => {
      const cert = socket.getPeerCertificate();
      const fingerprint = cert && cert.raw ? crypto.createHash('sha256').update(cert.raw).digest('hex') : '';
      if (fingerprint !== pin) {
        req.destroy(new Error('UniFi TLS certificate changed; verify it before updating UNIFI_TLS_SHA256'));
        return;
      }
      req.end(payload);
    }));
  });
  const site = env('UNIFI_SITE', 'default');
  const groupPath = `/proxy/network/api/s/${site}/rest/firewallgroup/${env('UNIFI_BLOCK_GROUP_ID')}`;
  return {
    login: () => request('POST', '/api/auth/login', { username: env('UNIFI_USERNAME'), password: env('UNIFI_PASSWORD') }),
    logout: () => request('POST', '/api/auth/logout', {}).catch(() => null),
    getGroup: async () => {
      const res = await request('GET', groupPath);
      const group = res && Array.isArray(res.data) ? res.data[0] : null;
      if (!group || !group._id) throw new Error('Block group not found');
      // UniFi omits group_members when the group is empty.
      if (!Array.isArray(group.group_members)) group.group_members = [];
      return group;
    },
    putGroup: (group) => request('PUT', groupPath, group),
    get: async (path) => {
      const res = await request('GET', `/proxy/network/api/s/${site}${path}`);
      return (res && res.data) || [];
    },
    // Wi-Fi and wired client block (UniFi "Block" in the client list).
    stamgr: (cmd, mac) => request('POST', `/proxy/network/api/s/${site}/cmd/stamgr`, { cmd, mac }),
  };
};
// ---- end UniFi client ----
