# linkerd-mesh

Cluster-wide pieces that let workloads run inside the Linkerd mesh.

- `tcp-probe-policy.yaml`: a native MutatingAdmissionPolicy. In namespaces labelled
  `linkerd.white.fm/meshed=true` it rewrites `tcpSocket` probes into exec probes that
  connect to 127.0.0.1. Otherwise the proxy accepts every probe connection and the
  probes always pass.
- `netpol/<namespace>.sops.yaml`: one `<policy>-l5d` sibling for every NetworkPolicy
  in a meshed namespace. Each sibling:
  - allows TCP 4143 (the proxy's inbound port) to or from the same peers as every
    port-scoped rule. Opaque-port traffic (Postgres, Redis, MySQL and similar)
    arrives on 4143 with the real port in a header.
  - for egress-isolating policies, also allows the Linkerd control plane (8080,
    8086, 8090) and kube-dns, for exactly the same pods.

  The files are encrypted (spec only) because some source policies are SOPS-encrypted.

## Meshing a namespace

1. Add `linkerd.io/inject: enabled` (annotation) and `linkerd.white.fm/meshed: "true"`
   (label) to its Namespace manifest, or to the Argo app's
   `syncPolicy.managedNamespaceMetadata` when the app creates the namespace.
2. Regenerate its siblings: `scripts/linkerd/np-mirror.sh <ns>` applies them live.
   Then export them into `netpol/<ns>.sops.yaml` and list the file in `ksops.yaml`.
3. Restart the workloads. For single-replica Deployments with a ReadWriteOnce volume,
   use the Recreate strategy; surge pods can't attach the volume.

When you change a namespace's own NetworkPolicies, rerun step 2. Otherwise the siblings
go stale.

## Inbound policy

`policy/` lists the ports that accept clients without a mesh identity. Every other
port follows `proxy.defaultInboundPolicy` in the control plane values.

- `lan-ports.yaml`: LoadBalancer and NodePort ports with LAN clients.
- `own-tls-ports.yaml`: admission webhooks and HTTPS ports that carry their own TLS.
- `kubelet-ports.yaml`: health checks the proxy does not recognise as probes, such as
  one that follows a redirect. Only mesh identities and node addresses are allowed.
  Prometheus is here too, for queries through the API server's service proxy. Other
  apps refuse that route, so use `kubectl port-forward` for them.
- `authentication.yaml`: the node addresses. Add both addresses of a new node.

When you add a LoadBalancer or an admission webhook, add its port here.

Clients outside the mesh (hostNetwork pods, the VPN and Tailscale exceptions below)
get refused on every port that is not listed, so give them an explicit policy too.
A refusal is a 403 from the proxy, logged as `Request denied` or `Connection denied`.

## Per-workload exceptions

- `linkerd.io/inject: disabled`: VPN and gluetun pods, Tailscale routers, the obfs4
  bridge. Their iptables or routing conflicts with the proxy's redirect.
- `config.linkerd.io/skip-inbound-ports`: ports that must see real client IPs or
  already carry their own end-to-end TLS. Postfix 25/465, Technitium
  53/443/853/8443, dnscrypt 53, DERP 8443, promtail syslog 1514, and the Envoy
  listeners 10080/10443.
- `config.linkerd.io/opaque-ports`: server-speaks-first protocols. SDR rtl_tcp
  1234/1235 and SoapyRemote 55132, plus the defaults set in the control plane values.
- Not meshed by design: kube-system, cert-manager (it issues the mesh identity),
  longhorn-system, metallb-system and local-path-storage.
- hostNetwork pods can't take a proxy, so these stay unmeshed (agreed exceptions):
  homebridge and scrypted (HomeKit mDNS on the LAN needs the host network), nut
  (the pods only install NUT onto each node's systemd; UPS traffic is host to
  host), and the synology-csi node plugin (iSCSI runs from the host). The
  synology-csi controller and snapshotter are meshed.
- Runtime security agents: tetragon (host-network agent) and kubescape (the
  unmeshed kube-apiserver calls its storage APIService, which
  `all-authenticated` would refuse) stay unmeshed. The velociraptor server is
  meshed, with its client frontend 8000 in `skip-inbound-ports` (clients are on
  the host network and the channel has its own pinned TLS); the client
  DaemonSet has `linkerd.io/inject: disabled`.
