//@include lib_common
//@include lib_ip
//@include lib_loki
// Every 5 minutes: new local CrowdSec decisions (its http notification writes
// job="crowdsec_decisions" to Loki with the source IP). CrowdSec already bans
// for 4 h; this asks whether a longer block is worth it.
const now = Date.now();
const streams = await lokiRange('{job="crowdsec_decisions"}', now - 6 * 60 * 1000, now, 2000);
const out = [];
for (const s of streams) {
  for (const [ts, line] of s.values || []) {
    const ip = normalizeIp((line.match(/(?:^| )ip=(\S+)/) || [])[1]);
    if (!ip || !isPublicIp(ip)) continue;
    const scenario = (line.match(/(?:^| )scenario=(\S+)/) || [])[1] || 'unknown';
    out.push({ json: {
      ip,
      source: 'CrowdSec',
      severity: 'HIGH',
      detail: `CrowdSec ${scenario} (${(line.match(/ duration=(\S+)/) || [])[1] || '4h'} ban)`,
      hits: 1,
      at: Math.floor(Number(ts) / 1e6) || now,
    } });
  }
}
return out;
