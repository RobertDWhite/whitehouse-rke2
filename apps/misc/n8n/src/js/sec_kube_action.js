//@include lib_common
// Signed link (POST): acknowledge Kubernetes access, or escalate it.
const state = $getWorkflowStaticData('global');
for (const key of ['acks', 'incidents']) state[key] = state[key] || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const key = `${q.u}|${q.ip}`;
if (q.a === 'kube_ack') {
  const hours = Number(env('KUBE_ACK_HOURS', '12'));
  state.acks[key] = Date.now() + hours * 3600000;
  await lokiLog('n8n_security_actions', `action=kube_ack user="${q.u}" ip=${q.ip} hours=${hours} via=link`);
  return reply(200, `OK - no prompts for ${q.u} from ${q.ip} for ${hours} hours`);
}
if (q.a === 'kube_notme') {
  delete state.acks[key];
  state.incidents[key] = new Date().toISOString();
  await lokiLog('n8n_security_actions', `action=kube_notme user="${q.u}" ip=${q.ip} via=link incident=true`);
  const steps = [
    `Unrecognised Kubernetes access by ${q.u} from ${q.ip}. Treat the credential as compromised:`,
    '1. Preserve evidence: Loki {job="kube-audit"} for this user and IP (30-day retention).',
    q.u.startsWith('system:serviceaccount:')
      ? `2. Rotate the service account token: delete its token Secret(s) and restart the workloads using ${q.u.split(':').slice(2).join('/')}.`
      : '2. Rotate the client credential (for system:admin: rotate the RKE2 client-admin certificate and replace every kubeconfig).',
    `3. Block ${q.ip} if it is not a LAN address, and review recent RBAC and Secret changes.`,
  ].join('\n');
  await notify('SECURITY', { title: `INCIDENT: Kubernetes access not recognised (${q.u})`, message: steps, priority: 5 });
  await notify('SERVER', { title: `INCIDENT: Kubernetes access not recognised (${q.u})`, message: steps, priority: 5 }).catch(() => null);
  return reply(200, 'Escalated. Follow the steps posted to the Security room.');
}
return reply(400, 'Rejected: unknown action');
