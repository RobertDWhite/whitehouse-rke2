//@include lib_common
//@include lib_ip
//@include lib_loki
// Every 15 minutes: public clients of the Envoy gateway that probe for common
// exploit paths or rack up 4xx responses. Public traffic arrives through
// cloudflared, so the client is cf-connecting-ip when the socket peer is a pod
// (10.42.0.0/16), otherwise the socket peer itself - the same rule as the
// CrowdSec envoy-json parser. Every public client also goes to the
// observation ledger for the daily MISP retro-hunt.
const PIPE = '{namespace="envoy-gateway-system",container="envoy"} |= "response_code"'
  + ' | json peer="downstream_remote_address", cf="[\\"cf-connecting-ip\\"]", rc="response_code", path="[\\"x-envoy-origin-path\\"]", host="[\\":authority\\"]"'
  + ' | __error__=""'
  + ' | label_format client=`{{ if and (ne .cf "") (hasPrefix "10.42." .peer) }}{{ .cf }}{{ else }}{{ regexReplaceAll ":[0-9]+$" .peer "" }}{{ end }}`';
const PROBE = '(?i).*(\\\\.env|\\\\.git/|wp-login|wp-admin|xmlrpc\\\\.php|phpmyadmin|/cgi-bin/|/actuator|/server-status|/\\\\.aws|/vendor/phpunit|/boaform|/HNAP1|/\\\\.DS_Store|/autodiscover|/owa/|/solr/|/console/|/\\\\.vscode|/_ignition).*';
const window = '[15m]';
const by = async (filter) => {
  const rows = await lokiInstant(`sum by (client) (count_over_time(${PIPE}${filter} ${window}))`);
  const m = {};
  for (const r of rows) if (isPublicIp(r.metric.client)) m[normalizeIp(r.metric.client)] = r.value;
  return m;
};
const all = await by('');
const bad = await by(' | rc=~"40[0-5]|429"');
const probe = await by(` | path=~"${PROBE}"`);
await ledger('ip', 'edge', ledgerNew($getWorkflowStaticData('global'), 'ip', Object.keys(all)));
const minProbe = Number(env('EDGE_MIN_PROBES', '3'));
const minBad = Number(env('EDGE_MIN_4XX', '40'));
const out = [];
for (const ip of Object.keys(all)) {
  const p = probe[ip] || 0;
  const b = bad[ip] || 0;
  if (p < minProbe && b < minBad) continue;
  out.push({ json: {
    ip,
    source: 'Edge scan',
    severity: p >= minProbe ? 'HIGH' : 'MEDIUM',
    detail: `${all[ip]} request(s) in 15 min through the gateway: ${p} exploit-path probe(s), ${b} 4xx`,
    hits: p + b,
    at: Date.now(),
  } });
}
return out;
