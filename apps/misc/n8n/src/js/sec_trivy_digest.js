//@include lib_common
//@include lib_k8s
//@include lib_llm
// Monday 09:00: Critical vulnerabilities with a fixed version available, in
// images that are running now (Trivy Operator VulnerabilityReports matched to
// live pods by owner + container). New since the last digest are called out.
// Reports are paged 25 at a time; only the matching findings are kept.
const state = $getWorkflowStaticData('global');
for (const key of ['seen', 'accepted']) state[key] = state[key] || {};
const now = Date.now();
for (const [k, t] of Object.entries(state.accepted)) if (t < now) delete state.accepted[k];
// Running workloads: "<ns>|<ReplicaSet/StatefulSet/DaemonSet/Job name>|<container>"
const running = new Set();
for (const pod of await k8sList('/api/v1/pods?fieldSelector=status.phase%3DRunning')) {
  const ref = (pod.metadata.ownerReferences || [])[0];
  const owner = ref ? ref.name : pod.metadata.name;
  for (const c of [...(pod.spec.containers || []), ...(pod.spec.initContainers || [])]) running.add(`${pod.metadata.namespace}|${owner}|${c.name}`);
}
const images = {};   // image -> { image, workloads:Set, vulns: Map(id -> v) }
let cont = '';
let pages = 0;
do {
  const res = await k8s('GET', `/apis/aquasecurity.github.io/v1alpha1/vulnerabilityreports?limit=25${cont ? `&continue=${encodeURIComponent(cont)}` : ''}`);
  pages += 1;
  for (const r of (res && res.items) || []) {
    const l = r.metadata.labels || {};
    const wk = `${l['trivy-operator.resource.namespace']}|${l['trivy-operator.resource.name']}|${l['trivy-operator.container.name']}`;
    if (!running.has(wk)) continue;
    const rep = r.report || {};
    if (!rep.summary || !rep.summary.criticalCount) continue;
    const art = rep.artifact || {};
    const image = `${(rep.registry && rep.registry.server) || ''}/${art.repository}:${art.tag || art.digest || ''}`.replace(/^\//, '');
    const entry = images[image] || (images[image] = { image, repo: `${(rep.registry && rep.registry.server) || ''}/${art.repository}`, workloads: new Set(), vulns: {} });
    entry.workloads.add(`${l['trivy-operator.resource.namespace']}/${l['trivy-operator.container.name']}`);
    for (const v of rep.vulnerabilities || []) {
      if (v.severity !== 'CRITICAL' || !v.fixedVersion) continue;
      entry.vulns[v.vulnerabilityID] = { id: v.vulnerabilityID, pkg: v.resource, installed: v.installedVersion, fixed: v.fixedVersion, title: String(v.title || '').slice(0, 90), score: v.score };
    }
  }
  cont = (res && res.metadata && res.metadata.continue) || '';
} while (cont && pages < 200);
const rows = Object.values(images)
  .filter((e) => Object.keys(e.vulns).length && !state.accepted[e.repo])
  .map((e) => {
    const vulns = Object.values(e.vulns);
    const fresh = vulns.filter((v) => !state.seen[`${e.repo}|${v.id}`]);
    return { image: e.image, repo: e.repo, workloads: [...e.workloads], count: vulns.length, fresh: fresh.length, top: vulns.sort((a, b) => (b.score || 0) - (a.score || 0)).slice(0, 4) };
  })
  .sort((a, b) => b.fresh - a.fresh || b.count - a.count);
for (const e of Object.values(images)) for (const id of Object.keys(e.vulns)) state.seen[`${e.repo}|${id}`] = state.seen[`${e.repo}|${id}`] || now;
for (const [k, t] of Object.entries(state.seen)) if (now - t > 180 * 86400000) delete state.seen[k];
if (!rows.length) {
  await notify('SECURITY', { title: 'Trivy weekly: no fixable Critical findings in running images', message: `${pages} report page(s) checked.`, priority: 1 });
  return [{ json: { images: 0 } }];
}
const schema = { type: 'object', properties: { digest: { type: 'string' } }, required: ['digest'] };
const system = 'You write a short weekly vulnerability digest for a home Kubernetes cluster. Input: running images with Critical CVEs that have a fixed version. In at most six plain-text sentences (no markdown), say which images to update first and why (new findings, internet-facing or security-sensitive workloads, remotely exploitable packages vs. build-time or CLI-only packages that are unlikely to be reachable). Be concrete: name images and packages.';
let digest;
try {
  digest = (await llmJson(system, rows.slice(0, 15), schema, 600)).digest;
} catch (error) {
  digest = `Local model unavailable (${errText(error)}).`;
}
const lines = rows.slice(0, 12).map((r) => `• ${r.image} (${r.workloads.slice(0, 2).join(', ')}): ${r.count} fixable critical${r.fresh ? `, ${r.fresh} new` : ''} - ${r.top.slice(0, 2).map((v) => `${v.id} ${v.pkg} ${v.installed}→${v.fixed}`).join('; ')}`);
await notify('SECURITY', {
  title: `Trivy weekly: ${rows.length} running image(s) with fixable Critical CVEs (${rows.reduce((n, r) => n + r.fresh, 0)} new)`,
  message: [digest, '', ...lines, rows.length > 12 ? `…and ${rows.length - 12} more` : ''].filter(Boolean).join('\n').slice(0, 3500),
  priority: rows.some((r) => r.fresh) ? 3 : 2,
  actions: rows.slice(0, 3).map((r) => ({ action: 'http', label: `Accept ${r.repo.split('/').pop().slice(0, 18)} 30d`,
    url: actionUrl('security/trivy', { a: 'trivy_accept', repo: r.repo }) })),
});
return [{ json: { images: rows.length, pages } }];
