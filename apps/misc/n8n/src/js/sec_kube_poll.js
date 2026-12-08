//@include lib_common
//@include lib_loki
//@include lib_llm
// Every 5 minutes: interactive access (exec/attach), secret reads by
// non-system users and RBAC changes outside Argo CD / the control plane, from
// the Kubernetes audit log. Grouped per identity + source IP; "It was me"
// silences that pair for KUBE_ACK_HOURS, "Not me" escalates.
const state = $getWorkflowStaticData('global');
for (const key of ['acks', 'notified']) state[key] = state[key] || {};
const now = Date.now();
for (const [k, t] of Object.entries(state.acks)) if (t < now) delete state.acks[k];
for (const [k, t] of Object.entries(state.notified)) if (now - t > 86400000) delete state.notified[k];
const ignoreUsers = env('KUBE_ACCESS_IGNORE_USERS', 'system:serviceaccount:velero:velero-server').split(',').map((s) => s.trim()).filter(Boolean);
const RBAC = ['roles', 'rolebindings', 'clusterroles', 'clusterrolebindings'];
const systemRbac = /^system:(serviceaccount:(argocd|kube-system|kyverno|cert-manager|trivy-system|linkerd|longhorn-system):|kube-|apiserver|node:)/;
const streams = await lokiRange('{job="kube-audit"} |~ "\\"(exec|attach|secrets|roles|rolebindings|clusterroles|clusterrolebindings)\\""', now - 6 * 60 * 1000, now, 3000);
const groups = {};
for (const s of streams) {
  for (const [, line] of s.values || []) {
    let e;
    try { e = JSON.parse(line); } catch (err) { continue; }
    if (e.stage && e.stage !== 'ResponseComplete') continue;
    const user = (e.user && e.user.username) || '';
    const ref = e.objectRef || {};
    const code = (e.responseStatus && e.responseStatus.code) || 0;
    if (!user || ignoreUsers.includes(user) || !(code === 101 || (code >= 200 && code < 300))) continue;
    let kind = null;
    if (['exec', 'attach'].includes(ref.subresource)) kind = 'exec';
    else if (ref.resource === 'secrets' && ['get', 'list', 'watch'].includes(e.verb) && !user.startsWith('system:')) kind = 'secret-read';
    else if (RBAC.includes(ref.resource) && ['create', 'update', 'patch', 'delete'].includes(e.verb) && !systemRbac.test(user)) kind = 'rbac-change';
    if (!kind) continue;
    const ip = (e.sourceIPs || [])[0] || '?';
    const key = `${user}|${ip}`;
    if (state.acks[key]) continue;
    const g = groups[key] || (groups[key] = { key, user, ip, kinds: new Set(), items: {}, agents: new Set() });
    g.kinds.add(kind);
    if (e.userAgent) g.agents.add(String(e.userAgent).split(' ')[0]);
    const cmd = [...String(e.requestURI || '').matchAll(/[?&]command=([^&]*)/g)].map((m) => decodeURIComponent(m[1].replace(/\+/g, ' '))).join(' ');
    const item = `${kind} ${e.verb} ${ref.resource || ''}${ref.subresource ? `/${ref.subresource}` : ''} ${ref.namespace ? `${ref.namespace}/` : ''}${ref.name || ''}${cmd ? ` $ ${cmd.slice(0, 80)}` : ''}`;
    g.items[item] = (g.items[item] || 0) + 1;
  }
}
const schema = { type: 'object', properties: { summary: { type: 'string' }, concern: { type: 'string', enum: ['routine', 'unusual', 'suspicious'] } }, required: ['summary', 'concern'] };
const system = 'You review Kubernetes API activity by one identity from one source IP in a home cluster run by a single administrator. In two plain-text sentences (no markdown), summarise what was done (exec into pods with which commands, secrets read, RBAC changed). Judge: routine (typical admin maintenance from the LAN, e.g. system:admin from 10.x), unusual, or suspicious (unknown identity, external IP, shells in sensitive namespaces, secret listing across namespaces).';
const out = [];
for (const g of Object.values(groups)) {
  const sig = `${g.key}|${[...g.kinds].sort().join(',')}`;
  if (state.notified[sig] && now - state.notified[sig] < 3600000) continue;
  // RBAC changes and secret reads first; repeated identical calls collapse.
  const rank = (i) => (i.startsWith('rbac') ? 0 : i.startsWith('secret') ? 1 : 2);
  const items = Object.entries(g.items).sort((a, b) => rank(a[0]) - rank(b[0]) || b[1] - a[1])
    .map(([i, n]) => (n > 1 ? `${i} (x${n})` : i));
  const shown = items.slice(0, 14);
  if (items.length > shown.length) shown.push(`…and ${items.length - shown.length} more distinct call(s)`);
  const facts = { identity: g.user, source_ip: g.ip, clients: [...g.agents], activity: shown };
  let a;
  try {
    a = await llmJson(system, facts, schema, 300);
    a.model = env('LLM_MODEL');
  } catch (error) {
    a = { summary: `Local model unavailable (${errText(error)}).`, concern: 'unusual', model: 'fallback' };
  }
  await notify('SECURITY', {
    title: `Kubernetes: ${[...g.kinds].join(', ')} by ${g.user} from ${g.ip} - was this you?`,
    message: [a.summary, '', ...shown.map((i) => `• ${i}`), '', `Client: ${[...g.agents].join(', ') || '?'}`, `Model: ${a.concern} (${a.model})`].join('\n').slice(0, 3500),
    priority: a.concern === 'suspicious' ? 5 : a.concern === 'unusual' ? 4 : 3,
    actions: [
      { action: 'http', label: 'It was me', url: actionUrl('security/kube', { a: 'kube_ack', u: g.user, ip: g.ip }) },
      { action: 'http', label: 'Not me', url: actionUrl('security/kube', { a: 'kube_notme', u: g.user, ip: g.ip }) },
    ],
  });
  state.notified[sig] = now;
  out.push({ json: { user: g.user, ip: g.ip, concern: a.concern } });
}
return out;
