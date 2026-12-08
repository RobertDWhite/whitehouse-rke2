//@include lib_common
// GET on a button link (from Matrix): show what will happen and a button that
// POSTs the same signed link. Nothing changes on GET, so link previews are safe.
const q = $json.query || {};
const describe = {
  block: () => [`Block ${q.ip}?`, `Adds ${q.ip} to the UniFi block group for ${env('SEC_BLOCK_DAYS', '30')} days.`, 'Block'],
  unblock: () => [`Unblock ${q.ip}?`, `Removes ${q.ip} from the UniFi block group.`, 'Unblock'],
  ignore: () => [`Ignore ${q.ip}?`, `No alerts about ${q.ip} for ${env('SEC_IGNORE_DAYS', '7')} days.`, 'Ignore'],
  retry: () => ['Retry in FileBot?', `Removes ${q.path} from the AMC exclude list so the next pass processes it again.`, 'Retry'],
  write: () => ['Write clean audio?', `Writes the clean audio tracks for ${q.path}.`, 'Write clean audio'],
  restart: () => [`Restart ${q.ns}/${q.name}?`, `Rolling restart of the ${q.kind} ${q.ns}/${q.name}.`, 'Restart'],
  delete_pod: () => [`Restart ${q.name}?`, `Deletes pod ${q.ns}/${q.name}; its StatefulSet recreates it.`, 'Restart pod'],
  restart_vpn: () => ['Restart every VPN backend?', 'Rolling restart of all vpn-proxy backends in media. Routes and the kill switch are not touched.', 'Restart VPN backends'],
  flush_dns: () => ['Flush the DNS cache?', 'Clears the Technitium resolver cache so failed lookups are retried upstream.', 'Flush cache'],
  falco_mute: () => ['Mute this Falco detection?', `No notifications for this rule/workload/executable for ${env('FALCO_MUTE_DAYS', '30')} days. Loki keeps the events; add a reviewed runtime-policy entry to classify it permanently.`, 'Mute'],
  dev_block: () => [`Block ${q.n || q.mac}?`, `UniFi blocks client ${q.mac} from the network until you unblock it.`, 'Block device'],
  dev_unblock: () => [`Unblock ${q.n || q.mac}?`, `UniFi lets client ${q.mac} connect again.`, 'Unblock'],
  dns_block: () => [`Block ${q.d} in DNS?`, `Adds ${q.d} (and its subdomains) to the blocked zone on every Technitium pod.`, 'Block domain'],
  dns_unblock: () => [`Unblock ${q.d}?`, `Removes ${q.d} from the blocked zone on every Technitium pod.`, 'Unblock'],
  dns_ignore: () => [`Ignore ${q.d}?`, `No DNS alerts about ${q.d} for ${env('SEC_IGNORE_DAYS', '7')} days.`, 'Ignore'],
  kube_ack: () => ['Yes, this was me', `No prompts for ${q.u} from ${q.ip} for ${env('KUBE_ACK_HOURS', '12')} hours. The audit log still records everything.`, 'It was me'],
  kube_notme: () => ['Report as NOT you?', `Escalates the access by ${q.u} from ${q.ip} as an incident with containment steps.`, 'Not me'],
  trivy_accept: () => [`Accept risk for ${q.repo}?`, `Leaves ${q.repo} out of the weekly Trivy digest for ${env('TRIVY_ACCEPT_DAYS', '30')} days.`, 'Accept 30 days'],
  hs_expire: () => [`Expire tailnet node ${q.n || q.id}?`, 'The node is logged out of the tailnet and must authenticate again.', 'Expire node'],
  ak_lock: () => [`Lock Authentik user ${q.u}?`, 'Deactivates the account: no new sign-ins until it is unlocked.', 'Lock user'],
  ak_unlock: () => [`Unlock Authentik user ${q.u}?`, 'Reactivates the account.', 'Unlock'],
};
const problem = verifySigned(q);
if (problem || !describe[q.a]) {
  const why = problem || 'unknown action';
  return { json: { status: 403, message: why, html: page('Link not valid', `Rejected: ${why}.`) } };
}
const [title, body, label] = describe[q.a]();
const query = Object.entries(q).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
const form = `<form method="post" action="?${escHtml(query)}"><button type="submit">${escHtml(label)}</button></form>`;
return { json: { status: 200, message: title, html: page(title, body, form) } };
