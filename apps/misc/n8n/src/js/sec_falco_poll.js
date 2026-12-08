//@include lib_common
//@include lib_loki
//@include lib_llm
//@include lib_k8s
// Every 10 minutes: Falco Error+ events that the reviewed runtime policy does
// not classify as expected (disposition="actionable"; the classifier is
// generated from security/runtime-policy.json at build time). Groups them per
// rule + workload + executable, asks the local model whether the activity
// fits the workload, and posts to the Security room with Mute / Restart links
// and a draft runtime-policy entry to review into Git.
const PIPELINE = __FALCO_PIPELINE__;
const state = $getWorkflowStaticData('global');
for (const key of ['notified', 'muted', 'pending']) state[key] = state[key] || {};
const now = Date.now();
for (const [k, t] of Object.entries(state.muted)) if (t < now) delete state.muted[k];
for (const [k, t] of Object.entries(state.notified)) if (now - t > 7 * 86400000) delete state.notified[k];
for (const [k, p] of Object.entries(state.pending)) if (now - p.at > 3 * 86400000) delete state.pending[k];

const query = '{source="syscall",priority=~"Emergency|Alert|Critical|Error"}' + PIPELINE + ' | disposition="actionable"';
const streams = await lokiRange(query, now - 11 * 60 * 1000, now, 1000);
const groups = {};
for (const s of streams) {
  const l = s.stream || {};
  const key = [l.rule, l.k8s_ns_name || 'host', l.soc_container || '', l.soc_image || '', l.soc_exe || '', l.soc_parent || ''].join('|');
  const g = groups[key] || (groups[key] = { key, labels: l, count: 0, pods: new Set(), sample: '' });
  g.count += (s.values || []).length;
  if (l.k8s_pod_name) g.pods.add(l.k8s_pod_name);
  if (!g.sample && s.values && s.values[0]) g.sample = String(s.values[0][1]).slice(0, 600);
}
const renotify = Number(env('FALCO_RENOTIFY_HOURS', '24')) * 3600000;
const cap = Number(env('SEC_MAX_NOTIFICATIONS_PER_RUN', '5'));
const schema = {
  type: 'object',
  properties: {
    summary: { type: 'string' },
    verdict: { type: 'string', enum: ['expected', 'investigate', 'contain'] },
    confidence: { type: 'string', enum: ['low', 'medium', 'high'] },
  },
  required: ['summary', 'verdict', 'confidence'],
};
const system = 'You review one Falco runtime-security detection from a home Kubernetes cluster. Explain in two or three plain-text sentences (no markdown) what the process did and whether that fits the workload, judging from the namespace, image and parent process; say when you cannot tell. Verdict: expected (normal for this workload; a reviewed policy entry should classify it), investigate (unclear, a human should look), or contain (looks like compromise; restart or isolate the workload).';
let sent = 0;
const out = [];
for (const g of Object.values(groups).sort((a, b) => b.count - a.count)) {
  if (state.muted[g.key] || (state.notified[g.key] && now - state.notified[g.key] < renotify)) continue;
  if (sent >= cap) break;
  const l = g.labels;
  const pod = [...g.pods][0] || '';
  let owner = null;
  if (pod && l.k8s_ns_name) {
    try {
      owner = podOwner(await k8s('GET', `/api/v1/namespaces/${encodeURIComponent(l.k8s_ns_name)}/pods/${encodeURIComponent(pod)}`));
    } catch (error) {
      owner = null;
    }
  }
  const facts = {
    rule: l.rule, priority: l.priority, host: l.hostname, namespace: l.k8s_ns_name, pods: [...g.pods].slice(0, 5),
    container: l.soc_container, image: `${l.soc_image || ''}:${l.soc_image_tag || ''}`, process: l.soc_process,
    executable: l.soc_exe, parent: l.soc_parent, file: l.soc_file, events_10min: g.count, sample: g.sample,
  };
  let a;
  try {
    a = await llmJson(system, facts, schema, 400);
    a.model = env('LLM_MODEL');
  } catch (error) {
    a = { summary: `Local model unavailable (${errText(error)}).`, verdict: 'investigate', confidence: 'low', model: 'fallback' };
  }
  // Draft entry in the runtime-policy.json format (pod name generalised).
  const draft = {
    id: `${l.k8s_ns_name || 'host'}-${(l.soc_process || 'proc').replace(/[^a-z0-9]+/gi, '-').toLowerCase()}`,
    rule: l.rule,
    fields: Object.fromEntries(Object.entries({
      k8s_ns_name: l.k8s_ns_name, k8s_pod_name: pod ? pod.replace(/-[a-z0-9]{8,10}-[a-z0-9]{5}$/, '-[a-z0-9]+-[a-z0-9]+').replace(/-[a-z0-9]{5}$/, '-[a-z0-9]+') : undefined,
      container: l.soc_container, image: l.soc_image, process: l.soc_process, exe: l.soc_exe, parent: l.soc_parent,
    }).filter(([, v]) => v)),
    owner: 'Robert', expires: new Date(now + 30 * 86400000).toISOString().slice(0, 10) + 'T00:00:00Z', evidence: '<why this is expected>',
  };
  const token = crypto.createHash('sha256').update(g.key).digest('hex').slice(0, 16);
  state.pending[token] = { key: g.key, at: now, label: `${l.rule} in ${l.k8s_ns_name || 'host'}/${l.soc_container || '?'}` };
  const actions = [{ action: 'http', label: 'Mute 30d', url: actionUrl('security/falco', { a: 'falco_mute', k: token }) }];
  if (owner && ['Deployment', 'StatefulSet'].includes(owner.kind) && restartAllowed(l.k8s_ns_name)) {
    actions.push({ action: 'http', label: 'Restart workload',
      url: actionUrl('security/falco', { a: 'restart', ns: l.k8s_ns_name, kind: owner.kind, name: owner.name }) });
  }
  await notify('SECURITY', {
    title: `Falco: ${l.rule} in ${l.k8s_ns_name || l.hostname} - ${a.verdict}`,
    message: [
      a.summary,
      '',
      `Priority ${l.priority} · ${g.count} event(s) in 10 min · host ${l.hostname || '?'}`,
      `Workload: ${l.k8s_ns_name || 'host'}/${pod || '-'} container ${l.soc_container || '-'}`,
      `Image: ${facts.image}`,
      `Process: ${l.soc_process || '?'} (${l.soc_exe || '?'}) parent ${l.soc_parent || '?'}${l.soc_file ? ` file ${l.soc_file}` : ''}`,
      `Model: ${a.verdict} (${a.confidence} confidence, ${a.model})`,
      '',
      'If expected, review this into security/runtime-policy.json:',
      JSON.stringify(draft),
    ].join('\n').slice(0, 3500),
    priority: a.verdict === 'contain' ? 5 : a.verdict === 'investigate' ? 4 : 3,
    click: 'https://grafana.internal.white.fm/d/security-soc/security-soc',
    actions,
  });
  state.notified[g.key] = now;
  sent += 1;
  out.push({ json: { key: g.key, verdict: a.verdict } });
}
return out;
