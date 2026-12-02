//@include lib_common
//@include lib_k8s
// Signed link (POST) -> restart a workload, restart a Technitium pod, restart
// every VPN backend, or flush the Technitium cache.
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const done = async (message) => {
  await lokiLog('n8n_ops', `action=${q.a} ns=${q.ns || ''} name=${q.name || ''} via=link`);
  await notify('SERVER', { outcome: true, title: `Done: ${message}` });
  return reply(200, message);
};
try {
  if (q.a === 'restart') {
    if (!restartAllowed(q.ns)) return reply(403, `Restarts in ${q.ns} are not enabled`);
    if (!['Deployment', 'StatefulSet'].includes(q.kind)) return reply(400, 'Rejected: unsupported kind');
    await k8sRestart(q.ns, q.kind, q.name);
    return done(`restarted ${q.ns}/${q.name}`);
  }
  if (q.a === 'delete_pod') {
    if (q.ns !== 'technitium' || !/^technitium-\d+$/.test(q.name || '')) return reply(400, 'Rejected: only Technitium pods');
    await k8sDeletePod(q.ns, q.name);
    return done(`deleted pod ${q.ns}/${q.name}; the StatefulSet recreates it`);
  }
  if (q.a === 'restart_vpn') {
    const deps = await k8sList('/apis/apps/v1/namespaces/media/deployments');
    const names = deps.map((d) => d.metadata.name).filter((n) => n.startsWith('vpn-proxy-') && n !== 'vpn-proxy-lb');
    for (const n of names) await k8sRestart('media', 'Deployment', n);
    return done(`restarted ${names.length} VPN backends (${names.join(', ')})`);
  }
  if (q.a === 'flush_dns') {
    const res = await helpers.httpRequest({
      method: 'GET', json: true, timeout: 15000,
      url: `${env('TECHNITIUM_URL')}/api/cache/flush?token=${encodeURIComponent(env('TECHNITIUM_TOKEN'))}`,
    });
    if (!res || res.status !== 'ok') return reply(502, `Technitium answered: ${JSON.stringify(res).slice(0, 200)}`);
    return done('flushed the Technitium DNS cache');
  }
} catch (error) {
  return reply(502, `Failed: ${errText(error)}`);
}
return reply(400, 'Rejected: unknown action');
