//@include lib_common
//@include lib_ip
// UniFi IPS collector -> one candidate per event at or above SEC_IPS_MIN_SEVERITY
// with a public source address.
const order = ['VERY_LOW', 'LOW', 'MEDIUM', 'HIGH', 'VERY_HIGH', 'CRITICAL'];
const min = Math.max(0, order.indexOf(env('SEC_IPS_MIN_SEVERITY', 'HIGH').toUpperCase()));
const out = [];
for (const item of $input.all()) {
  if (!bearerOk(item.json.headers, env('INBOUND_TOKEN_OBSERVABILITY'))) {
    console.log('Rejected IPS webhook call: missing or wrong bearer token');
    continue;
  }
  const events = Array.isArray(item.json.body && item.json.body.events) ? item.json.body.events : [];
  for (const event of events) {
    const ip = normalizeIp(event.src_ip);
    if (!ip || !isPublicIp(ip) || order.indexOf(String(event.severity)) < min) continue;
    out.push({ json: {
      ip,
      source: 'UniFi IPS',
      severity: String(event.severity),
      detail: `${event.action || 'detected'} ${event.title || 'intrusion attempt'} -> ${event.dst_ip || 'unknown target'}`,
      hits: 1,
      at: Number(event.ts) || Date.now(),
    } });
  }
}
return out;
