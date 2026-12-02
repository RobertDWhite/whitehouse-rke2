//@include lib_common
// FileBot watcher sidecar -> one item per AMC event.
const out = [];
for (const item of $input.all()) {
  if (!bearerOk(item.json.headers, env('INBOUND_TOKEN_FILEBOT'))) {
    console.log('Rejected FileBot webhook call: missing or wrong bearer token');
    continue;
  }
  for (const e of (item.json.body && item.json.body.events) || []) {
    if (!['moved', 'failed', 'skipped', 'run_failed'].includes(e.event)) continue;
    out.push({ json: {
      event: e.event,
      source: e.source || null,
      dest: e.dest || null,
      reason: e.reason || null,
      tail: Array.isArray(e.tail) ? e.tail.slice(-6) : [],
      at: e.at || new Date().toISOString(),
    } });
  }
}
return out;
