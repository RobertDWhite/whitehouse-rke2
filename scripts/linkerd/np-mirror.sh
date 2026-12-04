#!/usr/bin/env bash
# For each NetworkPolicy in a namespace, add a sibling "<name>-l5d" that allows
# TCP 4143 (the Linkerd proxy's inbound port) to/from the same peers as every
# port-restricted rule. Meshed clients send opaque-port traffic (Postgres,
# Redis, MySQL, ...) to 4143 with the real port in a transport header, so
# without this the original port-scoped rules drop it.
# Each egress-isolating policy's sibling also allows the Linkerd control plane
# (identity 8080, destination 8086, policy 8090) for exactly the same pods.
# Usage: np-mirror.sh <namespace>   (idempotent)
set -euo pipefail
NS=$1
kubectl -n "$NS" get netpol -o json | jq -c '
  .items[]
  | select(.metadata.name | endswith("-l5d") | not)
  | select(.metadata.name != "allow-linkerd-control-plane")
  | . as $np
  | {
      ing: [ (.spec.ingress // [])[] | select(.ports) | ({ports: [{port: 4143, protocol: "TCP"}]} + (if .from then {from: .from} else {} end)) ],
      eg:  ( [ (.spec.egress  // [])[] | select(.ports) | ({ports: [{port: 4143, protocol: "TCP"}]} + (if .to then {to: .to} else {} end)) ]
             # pods this policy egress-isolates must still reach the Linkerd control plane
             + (if ((.spec.policyTypes // []) | index("Egress")) then
                 [{to: [{namespaceSelector: {matchLabels: {"kubernetes.io/metadata.name": "linkerd"}}}],
                   ports: [{port: 8080, protocol: "TCP"}, {port: 8086, protocol: "TCP"}, {port: 8090, protocol: "TCP"}]},
                  # the proxy resolves the control plane by DNS name
                  {to: [{namespaceSelector: {matchLabels: {"kubernetes.io/metadata.name": "kube-system"}},
                         podSelector: {matchLabels: {"k8s-app": "kube-dns"}}}],
                   ports: [{port: 53, protocol: "UDP"}, {port: 53, protocol: "TCP"}]}]
               else [] end) )
    } as $m
  | select(($m.ing | length) + ($m.eg | length) > 0)
  | {
      apiVersion: "networking.k8s.io/v1",
      kind: "NetworkPolicy",
      metadata: {name: ($np.metadata.name + "-l5d"), namespace: $np.metadata.namespace,
                 labels: {"app.kubernetes.io/part-of": "linkerd-mesh"}},
      spec: ({podSelector: $np.spec.podSelector,
              policyTypes: [ (if ($m.ing | length) > 0 then "Ingress" else empty end), (if ($m.eg | length) > 0 then "Egress" else empty end) ]}
             + (if ($m.ing | length) > 0 then {ingress: $m.ing} else {} end)
             + (if ($m.eg | length) > 0 then {egress: $m.eg} else {} end))
    }' | while read -r np; do echo "$np" | kubectl apply -f - >/dev/null && echo "  mirrored $(echo "$np" | jq -r .metadata.name)"; done
