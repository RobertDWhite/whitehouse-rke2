//@include lib_common
//@include lib_unifi
// Signed link (POST): block or unblock a client in UniFi.
const state = $getWorkflowStaticData('global');
state.blocked = state.blocked || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const mac = String(q.mac || '').toLowerCase();
if (!/^([0-9a-f]{2}:){5}[0-9a-f]{2}$/.test(mac)) return reply(400, 'Rejected: not a MAC address');
const cmd = { dev_block: 'block-sta', dev_unblock: 'unblock-sta' }[q.a];
if (!cmd) return reply(400, 'Rejected: unknown action');
const unifi = unifiClient();
try {
  await unifi.login();
  await unifi.stamgr(cmd, mac);
} catch (error) {
  return reply(502, `UniFi: ${errText(error)}`);
} finally {
  await unifi.logout();
}
const name = q.n || mac;
await lokiLog('n8n_security_actions', `action=${q.a} mac=${mac} via=link`);
if (q.a === 'dev_block') {
  state.blocked[mac] = new Date().toISOString();
  await notify('SECURITY', { title: `Blocked device ${name}`, message: `${mac} can no longer connect (UniFi client block).`,
    actions: [{ action: 'http', label: 'Undo', url: actionUrl('security/device', { a: 'dev_unblock', mac, n: name }) }] });
  return reply(200, `Blocked ${name}`);
}
delete state.blocked[mac];
await notify('SECURITY', { outcome: true, title: `Unblocked device ${name}`, message: mac });
return reply(200, `Unblocked ${name}`);
