// ---- IP helpers ----
const ipv4ToInt = (ip) => {
  const parts = String(ip).split('.');
  if (parts.length !== 4 || parts.some((p) => !/^\d{1,3}$/.test(p) || Number(p) > 255)) return null;
  return parts.reduce((acc, p) => acc * 256 + Number(p), 0);
};
const inCidr4 = (ip, cidr) => {
  const [base, bits = '32'] = cidr.split('/');
  const a = ipv4ToInt(ip);
  const b = ipv4ToInt(base);
  if (a === null || b === null) return false;
  const size = 2 ** (32 - Number(bits));
  return Math.floor(a / size) === Math.floor(b / size);
};
const PRIVATE_V4 = [
  '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12',
  '192.0.0.0/24', '192.0.2.0/24', '192.168.0.0/16', '198.18.0.0/15', '198.51.100.0/24',
  '203.0.113.0/24', '224.0.0.0/3',
];
const normalizeIp = (raw) => {
  let ip = String(raw || '').trim().replace(/^\[|\]$/g, '');
  const mapped = ip.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/i);
  if (mapped) ip = mapped[1];
  if (ipv4ToInt(ip) !== null) return ip;
  if (/^[0-9a-f:]+$/i.test(ip) && ip.includes(':') && ip.length <= 39) return ip.toLowerCase();
  return null;
};
const isPublicIp = (raw) => {
  const ip = normalizeIp(raw);
  if (!ip) return false;
  if (ip.includes(':')) {
    return !(ip === '::' || ip === '::1' || /^f[cd]/.test(ip) || /^fe[89ab]/.test(ip) || /^ff/.test(ip) || /^2001:db8:/.test(ip));
  }
  if (PRIVATE_V4.some((c) => inCidr4(ip, c))) return false;
  const allow = env('SEC_ALLOWLIST').split(',').map((s) => s.trim()).filter(Boolean);
  return !allow.some((c) => (c.includes('/') ? inCidr4(ip, c) : c === ip));
};
const IPV4_RE = /\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b/g;
// ---- end IP helpers ----
