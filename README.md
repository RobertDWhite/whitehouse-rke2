# whitehouse-rke2

## (AI Summary)

This repository describes a self-hosted [RKE2](https://docs.rke2.io/) Kubernetes cluster managed through [Argo CD](https://argo-cd.readthedocs.io/). It brings local AI inference and transcription, communications, media libraries, home automation, and research applications together on a shared platform.

Hybrid post-quantum cryptography (PQC) protects selected connections and encrypted files. The scope varies by service: a tunnel can require post-quantum key exchange, a DNS client can negotiate it, and a backup job can encrypt an archive for a hybrid recipient.

*Reviewed December 13, 2026. This overview describes the architecture and selected workloads. It omits private endpoints, host assignments, access procedures, and operational status.*

## Post-quantum cryptography

Hybrid key exchange combines a classical algorithm with a post-quantum algorithm. For example, `X25519MLKEM768` combines X25519 with ML-KEM-768. Each connection negotiates its own keys, and the protection ends where that connection terminates.

| Scope | Configuration | What it covers |
| --- | --- | --- |
| Cloudflare Tunnel | The deployed connectors use QUIC with strict post-quantum mode enabled. | The connection from each connector to the Cloudflare edge. Browser and origin connections have separate TLS settings. |
| Encrypted DNS | The Technitium DNS server supports `X25519MLKEM768` for TLS 1.3. | DNS over HTTPS and DNS over TLS when the client and server negotiate the hybrid group. |
| Service mesh | Linkerd supports hybrid key exchange for mutual TLS between compatible proxies. | Connections between participating proxies. Mesh membership alone does not establish which group a session negotiated. |
| Encrypted manifests | SOPS rules specify hybrid `age` recipients. | The encrypted fields of files written with those recipients. Changing a rule does not re-encrypt existing files. |
| Database backups | The Tally PostgreSQL backup job specifies a hybrid `age` recipient. | The exported backup archive. The live database volume has a separate encryption policy. |

Key exchange and certificate signatures serve different purposes. Negotiating a hybrid group establishes how the peers derive session keys; it says nothing about the algorithm that signed their certificates.

## Workloads

The following examples illustrate how applications use the cluster. The repository also contains deployment definitions for workloads that run periodically or on demand.

| Area | Examples |
| --- | --- |
| Local AI and audio | vLLM serves Qwen models alongside Ollama. Riffado handles transcription, and ZeroClaw is the local personal agent on Matrix and iMessage. |
| Messaging and automation | Synapse hosts Matrix conversations. n8n coordinates workflows across services. |
| Media | Immich manages photos and video. Audiobookshelf serves spoken-word libraries. |
| Personal applications | Tally, Meerkat, and Jetlog provide finance, contact management, and flight logging tools. |
| Home automation | Homebridge and Scrypted connect devices and media sources to home automation systems. |
| Radio and research | The software-defined radio pipeline captures and decodes signals. Other projects cover aircraft tracking, astronomy, weather, and public disclosures. |
| Integrations | Custom Model Context Protocol (MCP) servers expose application functions to compatible clients, including media search and inventory queries. |

## Platform services

- **Compute:** The cluster combines ARM64 and AMD64 hosts. GPU workloads share the platform with general-purpose services, while radio applications require access to receiver hardware.
- **Networking and identity:** Envoy Gateway routes application traffic, cert-manager manages certificates, Technitium provides DNS, and Authentik supplies single sign-on for integrated applications.
- **Secrets:** SOPS and ksops handle encrypted values in Git. External Secrets brings vault-managed values into Kubernetes.
- **Storage and recovery:** Longhorn provides distributed block storage. NAS-backed volumes accommodate larger datasets. Velero and application-specific exports support recovery at different levels.
- **Observability:** Prometheus collects metrics, Loki aggregates logs, and Grafana presents both in dashboards.

## GitOps and repository layout

Argo CD reconciles applications against the desired state in Git. To trace a workload, start with its Application or ApplicationSet, follow the source path or chart reference, then review the values and overlays that shape the deployment.

| Directory | Purpose |
| --- | --- |
| [`bootstrap/`](bootstrap/) | Entry points for custom resource definitions, repository registration, and the root Argo CD application. |
| [`argo-cd/`](argo-cd/) | Application definitions, ApplicationSets, and chart configuration. |
| [`platform/`](platform/) | Shared controllers and infrastructure services. |
| [`apps/`](apps/) | Workload manifests and application code grouped by domain. |
| [`images/`](images/) | Custom container builds. |
| [`provisioning/`](provisioning/) | Host provisioning templates and supporting files. |

Git records deployment intent. Verify rollout status in Argo CD and Kubernetes, then check the application itself. For a PQC change, verify the negotiated group on the relevant connection or the recipient type on the resulting encrypted file.
