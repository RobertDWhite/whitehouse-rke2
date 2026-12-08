//@include lib_common
// Daily 07:00: Certificate Transparency (crt.sh) for each zone in CT_DOMAINS.
// The first run records every unexpired certificate as a baseline. Later runs
// report new certificates whose issuer organisation is not in
// CT_EXPECTED_ISSUERS (cert-manager uses Let's Encrypt; Cloudflare's edge uses
// Google Trust Services / Let's Encrypt / SSL.com).
const state = $getWorkflowStaticData('global');
state.seen = state.seen || {};
const now = Date.now();
const expected = env('CT_EXPECTED_ISSUERS', "Let's Encrypt,Google Trust Services,SSL Corporation,Cloudflare").split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
const issuerOrg = (name) => ((String(name).match(/O=("[^"]+"|[^,]+)/) || [])[1] || String(name)).replace(/"/g, '').trim();
const domains = env('CT_DOMAINS').split(',').map((s) => s.trim()).filter(Boolean);
const unexpected = [];
const failures = [];
let fresh = 0;
for (const zone of domains) {
  let certs;
  try {
    certs = await helpers.httpRequest({ url: 'https://crt.sh/', qs: { q: `%.${zone}`, output: 'json', exclude: 'expired' }, json: true, timeout: 45000,
      headers: { 'User-Agent': 'homelab-ct-watch' } });
  } catch (error) {
    failures.push(`${zone}: ${errText(error)}`);
    continue;
  }
  const baseline = !state.seen[`zone:${zone}`];
  state.seen[`zone:${zone}`] = now;
  for (const c of Array.isArray(certs) ? certs : []) {
    const id = String(c.id);
    if (state.seen[id]) continue;
    state.seen[id] = Date.parse(c.not_after) || now + 400 * 86400000;
    if (baseline) continue;
    fresh += 1;
    const org = issuerOrg(c.issuer_name);
    if (!expected.some((e) => org.toLowerCase().includes(e))) {
      unexpected.push({ id, zone, org, names: String(c.name_value || c.common_name).split('\n').slice(0, 4).join(', '), notBefore: c.not_before });
    }
  }
}
for (const [k, t] of Object.entries(state.seen)) if (!k.startsWith('zone:') && t < now - 30 * 86400000) delete state.seen[k];
for (const u of unexpected.slice(0, 10)) {
  await notify('SECURITY', {
    title: `Certificate from an unexpected issuer: ${u.names.split(',')[0]}`,
    message: [`Issuer: ${u.org}`, `Names: ${u.names}`, `Valid from: ${u.notBefore}`, '',
      'Nothing in this cluster requests certificates from this issuer. If you did not order it, someone may be able to serve this name: check DNS (CAA records) and the issuing account.'].join('\n'),
    priority: 4,
    actions: [{ action: 'view', label: 'crt.sh', url: `https://crt.sh/?id=${u.id}` }],
  });
}
if (failures.length === domains.length && domains.length) {
  await notify('SECURITY', { title: 'CT watch: crt.sh unreachable', message: failures.slice(0, 3).join('\n'), priority: 2 });
}
return [{ json: { zones: domains.length, fresh, unexpected: unexpected.length, failures } }];
