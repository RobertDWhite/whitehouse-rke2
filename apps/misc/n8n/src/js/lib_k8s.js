// ---- Kubernetes API client (n8n service account; K8S_TOKEN / K8S_CA) ----
const k8sHttps = require('https');
const k8s = (method, path, body, contentType) => new Promise((resolve, reject) => {
  const payload = body === undefined ? '' : JSON.stringify(body);
  const headers = { Authorization: `Bearer ${env('K8S_TOKEN')}`, Accept: 'application/json' };
  if (payload) {
    headers['Content-Type'] = contentType || 'application/json';
    headers['Content-Length'] = Buffer.byteLength(payload);
  }
  const req = k8sHttps.request({
    host: 'kubernetes.default.svc', port: 443, method, path, headers,
    ca: env('K8S_CA'), timeout: 20000,
  }, (res) => {
    const chunks = [];
    res.on('data', (c) => chunks.push(c));
    res.on('end', () => {
      const text = Buffer.concat(chunks).toString();
      if (res.statusCode < 200 || res.statusCode >= 300) {
        reject(new Error(`k8s ${method} ${path.split('?')[0]} -> HTTP ${res.statusCode}`));
        return;
      }
      try { resolve(text ? JSON.parse(text) : null); } catch (e) { resolve(null); }
    });
  });
  req.on('timeout', () => req.destroy(new Error('k8s request timed out')));
  req.on('error', reject);
  req.end(payload);
});
const k8sList = async (path) => ((await k8s('GET', path)) || {}).items || [];
// Same effect as `kubectl rollout restart`.
const k8sRestart = (ns, kind, name) => k8s('PATCH',
  `/apis/apps/v1/namespaces/${encodeURIComponent(ns)}/${kind === 'StatefulSet' ? 'statefulsets' : 'deployments'}/${encodeURIComponent(name)}`,
  { spec: { template: { metadata: { annotations: { 'n8n.white.fm/restartedAt': new Date().toISOString() } } } } },
  'application/strategic-merge-patch+json');
const k8sDeletePod = (ns, name) => k8s('DELETE', `/api/v1/namespaces/${encodeURIComponent(ns)}/pods/${encodeURIComponent(name)}`);
const restartAllowed = (ns) => env('RECOVERY_RESTART_NAMESPACES').split(',').map((s) => s.trim()).filter(Boolean).includes(ns);
// Deployment / StatefulSet that owns a pod (ReplicaSet name minus its hash).
const podOwner = (pod) => {
  const ref = (pod.metadata.ownerReferences || [])[0];
  if (!ref) return null;
  if (ref.kind === 'ReplicaSet') return { kind: 'Deployment', name: ref.name.replace(/-[a-z0-9]{5,10}$/, '') };
  if (ref.kind === 'StatefulSet' || ref.kind === 'DaemonSet') return { kind: ref.kind, name: ref.name };
  return { kind: ref.kind, name: ref.name };
};
const ago = (ms) => {
  const m = Math.round(ms / 60000);
  if (m < 90) return `${m} min`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h` : `${Math.round(h / 24)} days`;
};
// ---- end Kubernetes API client ----
