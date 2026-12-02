//@include lib_common
//@include lib_unifi
// Daily: remove expired blocks from the UniFi group. Members added by hand
// (no ledger entry) get a fresh expiry so the group cannot grow forever.
const state = $getWorkflowStaticData('global');
state.blocks = state.blocks || {};
if (!unifiConfigured()) return [];
const days = Number(env('SEC_BLOCK_DAYS', '30'));
const now = Date.now();
const unifi = unifiClient();
const removed = [];
try {
  await unifi.login();
  const group = await unifi.getGroup();
  const keep = [];
  for (const ip of group.group_members) {
    const entry = state.blocks[ip];
    if (!entry) {
      state.blocks[ip] = { at: new Date(now).toISOString(), expires: new Date(now + days * 86400000).toISOString(), adopted: true };
      keep.push(ip);
    } else if (Date.parse(entry.expires) <= now) {
      removed.push(ip);
    } else {
      keep.push(ip);
    }
  }
  for (const ip of Object.keys(state.blocks)) if (!group.group_members.includes(ip)) delete state.blocks[ip];
  if (removed.length) {
    await unifi.putGroup({ ...group, group_members: keep });
    removed.forEach((ip) => delete state.blocks[ip]);
  }
} finally {
  await unifi.logout();
}
for (const ip of removed) await lokiLog('n8n_security_actions', `action=expire ip=${ip} result=removed via=schedule`);
if (removed.length) {
  await notify('SECURITY', {
    title: `${removed.length} block(s) expired`, priority: 1, tags: ['hourglass'],
    message: removed.join(', '),
  });
}
return [{ json: { removed, active: Object.keys(state.blocks).length } }];
