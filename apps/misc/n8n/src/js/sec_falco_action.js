//@include lib_common
//@include lib_k8s
// Signed link (POST) from a Falco notification: mute a detection group for
// 30 days (notifications only; Loki keeps the evidence and the Alertmanager
// rule still fires), or restart the workload.
const state = $getWorkflowStaticData('global');
for (const key of ['muted', 'pending']) state[key] = state[key] || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
try {
  if (q.a === 'falco_mute') {
    const p = state.pending[q.k];
    if (!p) return reply(404, 'This detection is no longer pending (older than 3 days or already handled)');
    const days = Number(env('FALCO_MUTE_DAYS', '30'));
    state.muted[p.key] = Date.now() + days * 86400000;
    delete state.pending[q.k];
    await lokiLog('n8n_security_actions', `action=falco_mute key="${p.key}" days=${days} via=link`);
    await notify('SECURITY', { outcome: true, title: `Muted for ${days} days: ${p.label}`,
      message: 'n8n will not notify about this group again until then. Add a reviewed runtime-policy entry to classify it permanently.' });
    return reply(200, `Muted ${p.label} for ${days} days`);
  }
  if (q.a === 'restart') {
    if (!restartAllowed(q.ns)) return reply(403, `Restarts in ${q.ns} are not enabled (RECOVERY_RESTART_NAMESPACES)`);
    if (!['Deployment', 'StatefulSet'].includes(q.kind)) return reply(400, 'Rejected: unsupported kind');
    await k8sRestart(q.ns, q.kind, q.name);
    await lokiLog('n8n_security_actions', `action=restart ns=${q.ns} name=${q.name} reason=falco via=link`);
    await notify('SECURITY', { outcome: true, title: `Restarted ${q.ns}/${q.name}`, message: 'Rolling restart after a Falco detection.' });
    return reply(200, `Restarted ${q.ns}/${q.name}`);
  }
} catch (error) {
  return reply(502, `Failed: ${errText(error)}`);
}
return reply(400, 'Rejected: unknown action');
