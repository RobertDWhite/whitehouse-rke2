//@include lib_common
// Signed link (POST): expire a Headscale node, or lock / unlock an Authentik user.
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
try {
  if (q.a === 'hs_expire') {
    if (!/^\d+$/.test(String(q.id))) return reply(400, 'Rejected: bad node id');
    await helpers.httpRequest({ method: 'POST', url: `${env('HEADSCALE_URL')}/api/v1/node/${q.id}/expire`, json: true, timeout: 20000,
      headers: { Authorization: `Bearer ${env('HEADSCALE_API_KEY')}` }, body: {} });
    await lokiLog('n8n_security_actions', `action=hs_expire node=${q.id} via=link`);
    await notify('SECURITY', { outcome: true, title: `Expired tailnet node ${q.n || q.id}`, message: 'It must log in again before it can reach the tailnet.' });
    return reply(200, `Expired node ${q.n || q.id}`);
  }
  if (q.a === 'ak_lock' || q.a === 'ak_unlock') {
    if (!/^\d+$/.test(String(q.pk))) return reply(400, 'Rejected: bad user id');
    const active = q.a === 'ak_unlock';
    await helpers.httpRequest({ method: 'PATCH', url: `${env('AUTHENTIK_URL')}/api/v3/core/users/${q.pk}/`, json: true, timeout: 20000,
      headers: { Authorization: `Bearer ${env('AUTHENTIK_TOKEN')}` }, body: { is_active: active } });
    await lokiLog('n8n_security_actions', `action=${q.a} user="${q.u}" pk=${q.pk} via=link`);
    await notify('SECURITY', {
      outcome: active, title: `${active ? 'Unlocked' : 'Locked'} Authentik user ${q.u}`,
      message: active ? 'Sign-in is allowed again.' : 'The account is deactivated; existing sessions end at their next check.',
      actions: active ? [] : [{ action: 'http', label: 'Undo', url: actionUrl('security/identity', { a: 'ak_unlock', pk: q.pk, u: q.u }) }],
    });
    return reply(200, `${active ? 'Unlocked' : 'Locked'} ${q.u}`);
  }
} catch (error) {
  return reply(502, `Failed: ${errText(error)}`);
}
return reply(400, 'Rejected: unknown action');
