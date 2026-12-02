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
