//@include lib_common
//@include lib_tech
// Signed link (POST): block a domain on every Technitium pod, or ignore it.
const state = $getWorkflowStaticData('global');
state.ignored = state.ignored || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const d = String(q.d || '').toLowerCase();
if (!/^(?=.{3,253}$)([a-z0-9_-]{1,63}\.)+[a-z0-9-]{2,63}$/.test(d) || /white\.fm$|whitematter\.tech$/.test(d)) return reply(400, 'Rejected: not an external domain');
if (q.a === 'dns_ignore') {
  state.ignored[d] = Date.now() + Number(env('SEC_IGNORE_DAYS', '7')) * 86400000;
  await lokiLog('n8n_security_actions', `action=dns_ignore domain=${d} via=link`);
  return reply(200, `Ignoring ${d} for ${env('SEC_IGNORE_DAYS', '7')} days`);
}
if (q.a !== 'dns_block' && q.a !== 'dns_unblock') return reply(400, 'Rejected: unknown action');
const path = q.a === 'dns_block' ? '/api/blocked/add' : '/api/blocked/delete';
const done = [];
const failed = [];
for (const i of TECH_PODS) {
  let token;
  try {
    token = await techLogin(i);
    await techApi(i, token, path, { domain: d });
    done.push(i);
  } catch (error) {
    failed.push(`technitium-${i}: ${errText(error)}`);
  } finally {
    if (token) await techLogout(i, token);
  }
}
await lokiLog('n8n_security_actions', `action=${q.a} domain=${d} pods=${done.join(',')} failed=${failed.length} via=link`);
const verb = q.a === 'dns_block' ? 'Blocked' : 'Unblocked';
await notify('SECURITY', {
  outcome: q.a !== 'dns_block',
  title: `${verb} ${d} in DNS`,
  message: `${done.length}/${TECH_PODS.length} Technitium pods updated.${failed.length ? ` Failed: ${failed.join('; ')}` : ''}`,
  actions: q.a === 'dns_block' ? [{ action: 'http', label: 'Undo', url: actionUrl('security/dns', { a: 'dns_unblock', d }) }] : [],
});
return reply(failed.length ? 502 : 200, `${verb} ${d} on ${done.length}/${TECH_PODS.length} pods`);
