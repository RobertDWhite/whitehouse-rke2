//@include lib_common
//@include lib_ip
// Alertmanager security receiver -> candidate source IPs. Security alerts are
// aggregated by host, so besides any IP in labels/annotations this reads the
// alert's syslog window from Loki and takes the most frequent public sources.
const lokiIps = async (host, startsAt) => {
  if (!host || !/^[\w.-]+$/.test(host)) return {};
  const start = (Date.parse(startsAt) || Date.now()) - 10 * 60 * 1000;
  const end = Math.min(Date.now(), start + 20 * 60 * 1000);
  const query = `{job="syslog",host="${host}"}`;
  try {
    const res = await helpers.httpRequest({
      url: `${env('LOKI_URL')}/loki/api/v1/query_range`, json: true, timeout: 20000,
      qs: { query, start: `${start}000000`, end: `${end}000000`, limit: 2000, direction: 'backward' },
    });
    const counts = {};
    for (const stream of (res.data && res.data.result) || []) {
      for (const [, line] of stream.values || []) {
        for (const ip of String(line).match(IPV4_RE) || []) {
          if (isPublicIp(ip)) counts[ip] = (counts[ip] || 0) + 1;
        }
      }
    }
    return counts;
  } catch (error) {
    console.log(`Loki lookup for ${host} failed: ${errText(error)}`);
    return {};
  }
};
const out = [];
for (const item of $input.all()) {
  if (!bearerOk(item.json.headers, env('INBOUND_TOKEN_OBSERVABILITY'))) {
    console.log('Rejected Alertmanager webhook call: missing or wrong bearer token');
    continue;
  }
  for (const alert of (item.json.body && item.json.body.alerts) || []) {
    if (alert.status !== 'firing') continue;
    const labels = alert.labels || {};
    const notes = alert.annotations || {};
    const counts = {};
    for (const value of [...Object.values(labels), ...Object.values(notes)]) {
      for (const ip of String(value).match(IPV4_RE) || []) {
        if (isPublicIp(ip)) counts[ip] = (counts[ip] || 0) + 1;
      }
    }
    const host = labels.host || labels.hostname || labels.node;
    Object.entries(await lokiIps(host, alert.startsAt)).forEach(([ip, n]) => { counts[ip] = (counts[ip] || 0) + n; });
    const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 3);
    for (const [ip, hits] of top) {
      out.push({ json: {
        ip,
        source: labels.alertname || 'Alertmanager',
        severity: String(labels.severity || 'warning').toUpperCase(),
        detail: `${notes.summary || labels.alertname || 'security alert'}${host ? ` (host ${host})` : ''}`,
        hits,
        at: Date.parse(alert.startsAt) || Date.now(),
      } });
    }
  }
}
return out;
