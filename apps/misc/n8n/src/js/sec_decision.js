//@include lib_common
//@include lib_ip
//@include lib_unifi
//@include lib_cf
//@include lib_cs
// Phone button -> verify the signed link, then block / unblock / ignore.
const state = $getWorkflowStaticData('global');
for (const key of ['ignored', 'blocks', 'notified']) state[key] = state[key] || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const ip = normalizeIp(q.ip);
if (!ip || !isPublicIp(ip)) return reply(400, 'Rejected: not a public IP');
const action = q.a;
const day = 24 * 3600 * 1000;

if (action === 'ignore') {
  const days = Number(env('SEC_IGNORE_DAYS', '7'));
  state.ignored[ip] = Date.now() + days * day;
  await lokiLog('n8n_security_actions', `action=ignore ip=${ip} days=${days} via=link`);
  return reply(200, `Ignoring ${ip} for ${days} days`);
}
if (action !== 'block' && action !== 'unblock') return reply(400, 'Rejected: unknown action');
// IPv4 goes into the UniFi block group; IPv6 (common for tunnel clients) has
// no UniFi address group here, so it is blocked by CrowdSec only.
const v6 = ip.includes(':');
if (!v6 && !unifiConfigured() && !csConfigured()) {
  await notify('SECURITY', {
    outcome: true,
    title: `Block not applied: ${ip}`, priority: 3, tags: ['warning'],
    message: 'Blocking is not configured: set the UniFi or CrowdSec machine credentials for n8n.',
  });
  return reply(503, 'Blocking is not configured');
}
if (v6 && !csConfigured()) return reply(400, 'IPv6 needs the CrowdSec machine credentials (no UniFi ipv6 group)');

let changed = false;
if (!v6 && unifiConfigured()) {
  const unifi = unifiClient();
  try {
    await unifi.login();
    const group = await unifi.getGroup();
    const members = new Set(group.group_members);
    if (action === 'block' && !members.has(ip)) { members.add(ip); changed = true; }
    if (action === 'unblock' && members.has(ip)) { members.delete(ip); changed = true; }
    if (changed) await unifi.putGroup({ ...group, group_members: [...members] });
  } catch (error) {
    await lokiLog('n8n_security_actions', `action=${action} ip=${ip} result=error error="${errText(error)}"`);
    await notify('SECURITY', { outcome: true, title: `${action} failed: ${ip}`, priority: 4, tags: ['warning'], message: errText(error) });
    return reply(502, `UniFi update failed: ${errText(error)}`);
  } finally {
    await unifi.logout();
  }
}

if (action === 'block') {
  const days = Number(env('SEC_BLOCK_DAYS', '30'));
  const expires = new Date(Date.now() + days * day).toISOString();
  const previous = state.blocks[ip] || {};
  let cf = previous.cf || null;
  let edge = 'Cloudflare edge block not configured.';
  let bouncer = 'CrowdSec ban not configured.';
  if (csConfigured()) {
    try {
      await csBan(ip, days * 24, `n8n block via Matrix until ${expires.slice(0, 10)}`);
      bouncer = 'Also banned in CrowdSec: the Envoy bouncer rejects it on every site, including through the Cloudflare tunnel.';
    } catch (error) {
      bouncer = `CrowdSec ban failed: ${errText(error)}`;
    }
  }
  if (cfConfigured()) {
    try {
      if (!cf) cf = await cfBlock(ip, `n8n security block until ${expires.slice(0, 10)}`);
      edge = 'Also blocked at the Cloudflare edge (tunnel traffic).';
    } catch (error) {
      edge = `Cloudflare edge block failed: ${errText(error)}`;
    }
  }
  state.blocks[ip] = { at: new Date().toISOString(), expires, ...(cf ? { cf } : {}) };
  await lokiLog('n8n_security_actions', `action=block ip=${ip} result=${changed ? 'added' : 'already_present'} cloudflare=${cf ? 'yes' : 'no'} crowdsec=${csConfigured() ? 'yes' : 'no'} expires=${expires} via=link`);
  await notify('SECURITY', {
    title: `Blocked ${ip}`, priority: 2, tags: ['no_entry'],
    message: `${v6 ? 'IPv6: no UniFi group' : `${changed ? 'Added to' : 'Already in'} the UniFi block group`}; expires ${expires.slice(0, 10)}. ${bouncer}${cfConfigured() ? ` ${edge}` : ''}`,
    actions: [{ action: 'http', label: 'Undo',
      url: actionUrl('security/decision', { a: 'unblock', ip }) }],
  });
  return reply(200, `Blocked ${ip} until ${expires.slice(0, 10)}`);
}
try {
  await cfUnblock((state.blocks[ip] || {}).cf);
} catch (error) {
  console.log(`Cloudflare unblock failed: ${errText(error)}`);
}
if (csConfigured()) {
  try {
    await csUnban(ip);
  } catch (error) {
    console.log(`CrowdSec unban failed: ${errText(error)}`);
  }
}
delete state.blocks[ip];
await lokiLog('n8n_security_actions', `action=unblock ip=${ip} result=${changed ? 'removed' : 'not_present'} via=link`);
await notify('SECURITY', { outcome: true, title: `Unblocked ${ip}`, priority: 2, tags: ['white_check_mark'], message: 'Removed from the UniFi block group.' });
return reply(200, `Unblocked ${ip}`);
