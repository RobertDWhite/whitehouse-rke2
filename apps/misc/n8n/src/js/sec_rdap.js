//@include lib_common
// Whois via RDAP (rdap.org redirects to the responsible registry).
const ip = $json.ip;
let rdap;
try {
  const r = await helpers.httpRequest({
    url: env('RDAP_URL', 'https://rdap.org/ip/') + encodeURIComponent(ip),
    headers: { Accept: 'application/rdap+json, application/json' }, json: true, timeout: 12000,
  });
  const card = (entity, field) => {
    const rows = (entity.vcardArray && entity.vcardArray[1]) || [];
    const row = rows.find((x) => x[0] === field);
    return row ? row[3] : null;
  };
  const flat = [];
  const walk = (list) => (list || []).forEach((e) => { flat.push(e); walk(e.entities); });
  walk(r.entities);
  const registrant = flat.find((e) => (e.roles || []).includes('registrant')) || flat[0] || {};
  const abuse = flat.find((e) => (e.roles || []).includes('abuse'));
  rdap = {
    network: r.name || null,
    org: card(registrant, 'fn'),
    country: r.country || null,
    range: (r.cidr0_cidrs || []).map((c) => `${c.v4prefix || c.v6prefix}/${c.length}`).join(', ')
      || (r.startAddress ? `${r.startAddress} - ${r.endAddress}` : null),
    abuse: abuse ? card(abuse, 'email') : null,
  };
} catch (error) {
  rdap = { error: errText(error) };
}
return { json: { ...$json, rdap } };
