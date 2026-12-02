//@include lib_common
//@include lib_k8s
// Every 5 min: problems the self-heal watchdogs can't or won't fix.
//  - every VPN backend down (the kill switch holds; only the VPN can be fixed)
//  - Technitium below 2 serving pods (dns-watchdog stands down there) or dnscrypt down
//  - pods in CrashLoopBackOff for more than OPS_CRASHLOOP_MINUTES
//  - IntelOwl jobs stuck in pending
// Each problem is posted once (again after OPS_RENOTIFY_HOURS) with signed
// action links, and a "Recovered" note when it clears.
const dnsMod = require('dns');
const state = $getWorkflowStaticData('global');
state.problems = state.problems || {};
const now = Date.now();
const found = {};
const add = (key, p) => { found[key] = p; };
const errors = [];
const link = (label, params) => ({ action: 'http', label, url: actionUrl('ops/action', params) });

// 1. VPN backends
try {
  const deps = await k8sList('/apis/apps/v1/namespaces/media/deployments');
  const backends = deps.filter((d) => d.metadata.name.startsWith('vpn-proxy-') && !['vpn-proxy-lb'].includes(d.metadata.name)
    && (d.spec.replicas || 0) > 0);
  const up = backends.filter((d) => (d.status.readyReplicas || 0) > 0);
  if (backends.length && !up.length) {
    add('vpn-all-down', {
      title: 'VPN egress is down: no VPN backend is ready',
      message: `0 of ${backends.length} vpn-proxy backends are ready. The kill switch is holding, so routed VLANs and cluster egress are offline. `
        + 'Routes and the kill switch stay as they are; the fix is the VPN itself (provider status, credentials). '
        + 'The vpn-proxy watchdog already restarts backends every 3 minutes.',
      actions: [link('Restart all VPN backends', { a: 'restart_vpn' })],
    });
  }
} catch (error) { errors.push(`VPN check: ${errText(error)}`); }

// 2. DNS: Technitium pods that answer, and dnscrypt-proxy
try {
  const pods = await k8sList('/api/v1/namespaces/technitium/pods?labelSelector=app%3Dtechnitium');
  const probe = async (ip) => {
    const r = new dnsMod.promises.Resolver({ timeout: 2000, tries: 2 });
    r.setServers([ip]);
    try { await r.resolveSoa(env('DNS_PROBE_ZONE', 'internal.white.fm')); return true; } catch (e) { return false; }
  };
  const results = await Promise.all(pods.map(async (p) => ({ name: p.metadata.name, ok: p.status.podIP ? await probe(p.status.podIP) : false })));
  const serving = results.filter((r) => r.ok);
  if (pods.length && serving.length < Number(env('DNS_MIN_SERVING', '2'))) {
    const bad = results.filter((r) => !r.ok);
    add('dns-degraded', {
      title: `DNS degraded: ${serving.length} of ${pods.length} Technitium pods answering`,
      message: `Not answering: ${bad.map((b) => b.name).join(', ') || 'none'}. The dns-watchdog does not restart pods when fewer than 2 are serving, so this needs a decision.`,
      actions: [
        ...bad.slice(0, 3).map((b) => link(`Restart ${b.name}`, { a: 'delete_pod', ns: 'technitium', name: b.name })),
        link('Restart dnscrypt-proxy', { a: 'restart', ns: 'technitium', kind: 'Deployment', name: 'dnscrypt-proxy' }),
        link('Flush DNS cache', { a: 'flush_dns' }),
      ],
    });
  }
  const dc = await k8s('GET', '/apis/apps/v1/namespaces/technitium/deployments/dnscrypt-proxy');
  if (dc && !(dc.status.readyReplicas > 0)) {
    add('dnscrypt-down', {
      title: 'dnscrypt-proxy has no ready pods',
      message: 'Technitium forwards upstream lookups through dnscrypt-proxy. If the VPN pool recovered recently, restart dnscrypt-proxy and flush the Technitium cache.',
      actions: [
        link('Restart dnscrypt-proxy', { a: 'restart', ns: 'technitium', kind: 'Deployment', name: 'dnscrypt-proxy' }),
        link('Flush DNS cache', { a: 'flush_dns' }),
      ],
    });
  }
} catch (error) { errors.push(`DNS check: ${errText(error)}`); }

// 3. CrashLoopBackOff
state.crash = state.crash || {};
try {
  const pods = await k8sList('/api/v1/pods');
  const seen = {};
  for (const pod of pods) {
    const owner = podOwner(pod);
    if (!owner || owner.kind === 'Job') continue;
    const looping = [...(pod.status.containerStatuses || []), ...(pod.status.initContainerStatuses || [])]
      .filter((c) => c.state && c.state.waiting && c.state.waiting.reason === 'CrashLoopBackOff');
    if (!looping.length) continue;
    const ns = pod.metadata.namespace;
    const key = `crash:${ns}/${owner.name}`;
    seen[key] = true;
    state.crash[key] = state.crash[key] || now;
    if (now - state.crash[key] < Number(env('OPS_CRASHLOOP_MINUTES', '30')) * 60000) continue;
    const c = looping[0];
    const canRestart = restartAllowed(ns) && ['Deployment', 'StatefulSet'].includes(owner.kind);
    add(key, {
      title: `Crash loop: ${ns}/${owner.name}`,
      message: `${pod.metadata.name} container ${c.name} has been in CrashLoopBackOff for ${ago(now - state.crash[key])} (${c.restartCount} restarts).`
        + (canRestart ? '' : `\nRestarting from here is not enabled for ${ns} (RECOVERY_RESTART_NAMESPACES).`),
      actions: canRestart ? [link(`Restart ${owner.name}`, { a: 'restart', ns, kind: owner.kind, name: owner.name })] : [],
    });
  }
  for (const key of Object.keys(state.crash)) if (!seen[key]) delete state.crash[key];
} catch (error) { errors.push(`Crash-loop check: ${errText(error)}`); }

// 4. IntelOwl pending jobs (hourly)
if (env('INTELOWL_URL') && env('INTELOWL_API_TOKEN') && now - (state.intelowlAt || 0) > 3600000) {
  state.intelowlAt = now;
  try {
    const res = await helpers.httpRequest({
      method: 'GET', json: true, timeout: 15000,
      url: `${env('INTELOWL_URL')}/api/jobs?status=pending&ordering=received_request_time&page_size=1`,
      headers: { Authorization: `Token ${env('INTELOWL_API_TOKEN')}` },
    });
    const oldest = res && res.results && res.results[0];
    const age = oldest ? now - Date.parse(oldest.received_request_time) : 0;
    state.intelowlStuck = age > Number(env('OPS_INTELOWL_STUCK_HOURS', '2')) * 3600000
      ? { count: res.count, age } : null;
  } catch (error) { errors.push(`IntelOwl check: ${errText(error)}`); }
}
if (state.intelowlStuck) {
  add('intelowl-stuck', {
    title: 'IntelOwl jobs are not being processed',
    message: `${state.intelowlStuck.count} jobs pending; the oldest has waited ${ago(state.intelowlStuck.age)}. The Celery worker is probably not consuming its queue.`,
    actions: [link('Restart IntelOwl worker', { a: 'restart', ns: 'intelowl', kind: 'Deployment', name: 'intelowl-celery-worker' })],
  });
}

// Notify new / repeating problems; note recoveries.
const renotify = Number(env('OPS_RENOTIFY_HOURS', '12')) * 3600000;
let sent = 0;
for (const [key, p] of Object.entries(found)) {
  const prev = state.problems[key];
  if (prev && now - prev.notifiedAt < renotify) continue;
  if (sent >= 5) break;
  await notify('SERVER', { title: p.title, message: p.message, actions: p.actions });
  state.problems[key] = { title: p.title, since: prev ? prev.since : now, notifiedAt: now, actionable: (p.actions || []).length > 0 };
  await lokiLog('n8n_ops', `problem=${key} notified=true`);
  sent += 1;
}
for (const [key, prev] of Object.entries(state.problems)) {
  if (found[key]) continue;
  delete state.problems[key];
  // The recovery follows its alert: Actions room if the alert had links.
  await notify('SERVER', { outcome: prev.actionable !== false, title: `Recovered: ${prev.title}`, message: `Cleared after ${ago(now - prev.since)}.` });
  await lokiLog('n8n_ops', `problem=${key} recovered=true`);
}
if (errors.length) console.log(errors.join('\n'));
return [{ json: { problems: Object.keys(found), sent, errors } }];
