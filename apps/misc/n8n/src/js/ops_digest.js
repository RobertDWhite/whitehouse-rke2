//@include lib_common
//@include lib_k8s
// Daily: what has been unhealthy for a while and nothing pages about.
const state = $getWorkflowStaticData('global');
state.unhealthySince = state.unhealthySince || {};
const now = Date.now();
const day = 24 * 3600000;
const lines = [];
const seen = {};
const since = (key) => { seen[key] = true; state.unhealthySince[key] = state.unhealthySince[key] || now; return now - state.unhealthySince[key]; };

const apps = await k8sList('/apis/argoproj.io/v1alpha1/namespaces/argocd/applications');
const badApps = [];
for (const a of apps) {
  const health = (a.status && a.status.health && a.status.health.status) || 'Unknown';
  const sync = (a.status && a.status.sync && a.status.sync.status) || 'Unknown';
  if (health === 'Healthy' && sync === 'Synced') continue;
  const age = since(`app:${a.metadata.name}`);
  if (age >= day) badApps.push(`${a.metadata.name}: ${health}/${sync} for ${ago(age)}`);
}
if (badApps.length) lines.push(`Argo CD apps unhealthy or out of sync for over a day (${badApps.length}):`, ...badApps.slice(0, 25).map((s) => `• ${s}`));

try {
  const stores = await k8sList('/apis/external-secrets.io/v1/clustersecretstores');
  for (const s of stores) {
    const ready = ((s.status && s.status.conditions) || []).find((c) => c.type === 'Ready');
    if (ready && ready.status === 'True') continue;
    const age = since(`css:${s.metadata.name}`);
    lines.push(`• ClusterSecretStore ${s.metadata.name} not ready for ${ago(age)}: ${(ready && ready.message) || 'no status'}`);
  }
} catch (error) { lines.push(`• ClusterSecretStore check failed: ${errText(error)}`); }

const jobs = await k8sList('/apis/batch/v1/jobs');
const latest = {};
for (const j of jobs) {
  const ref = (j.metadata.ownerReferences || []).find((r) => r.kind === 'CronJob');
  if (!ref) continue;
  const key = `${j.metadata.namespace}/${ref.name}`;
  const t = Date.parse(j.metadata.creationTimestamp);
  if (!latest[key] || latest[key].t < t) latest[key] = { t, failed: (j.status.failed || 0) > 0 && !(j.status.succeeded > 0) };
}
const failedCrons = Object.entries(latest).filter(([, v]) => v.failed).map(([k]) => k);
if (failedCrons.length) lines.push(`CronJobs whose last run failed (${failedCrons.length}):`, ...failedCrons.slice(0, 25).map((s) => `• ${s}`));

const pods = await k8sList('/api/v1/pods');
const pending = pods.filter((p) => p.status.phase === 'Pending' && now - Date.parse(p.metadata.creationTimestamp) > 3600000)
  .map((p) => `${p.metadata.namespace}/${p.metadata.name}`);
if (pending.length) lines.push(`Pods pending for over an hour (${pending.length}):`, ...pending.slice(0, 15).map((s) => `• ${s}`));

for (const key of Object.keys(state.unhealthySince)) if (!seen[key]) delete state.unhealthySince[key];
if (!lines.length) return [{ json: { clean: true } }];
await notify('SERVER', { title: 'Daily cluster digest', message: lines.join('\n').slice(0, 3800), click: 'https://argocd.internal.white.fm' });
return [{ json: { lines: lines.length } }];
