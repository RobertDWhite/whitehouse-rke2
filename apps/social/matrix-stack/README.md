# matrix-stack

Synapse homeserver for `white.fm` (served at `matrix.white.fm`), with Element,
Cinny and FluffyChat web clients, hookshot, maubot, Postgres and Redis.

## Post-quantum status

Last verified 2026-12-05 against Synapse v1.166.0.

| Path | Key exchange | PQ? |
| --- | --- | --- |
| Clients → Envoy (`matrix.white.fm`, `white.fm`, `element.white.fm`) | TLS 1.3 `X25519MLKEM768` (classical X25519 fallback for old clients) | Yes |
| Envoy → Synapse, Synapse → Postgres/Redis | Linkerd mTLS, TLS 1.3 `X25519MLKEM768` (namespace is meshed) | Yes |
| Synapse → other homeservers (outbound federation) | Twisted + pyOpenSSL on the OpenSSL bundled with `cryptography` (4.0.x), default groups, so ML-KEM is offered; matrix.org negotiates `X25519MLKEM768` | Yes, when the peer supports it |
| Other homeservers → Synapse (inbound federation) | Same Envoy listener as clients | Yes, when the peer supports it |
| End-to-end encryption (Olm/Megolm) | Curve25519 / Ed25519 | **No** |
| Server signing keys (federation request signing) | Ed25519 | **No** (authentication, not secrecy) |

Transport is post-quantum, so recorded network traffic can't later be decrypted
by a quantum attacker. Message *contents* in encrypted rooms are protected by
Olm/Megolm, which are classical. That is a protocol limit, not something this
deployment can change: it needs a spec change plus client support.

Upstream work to watch:

- [matrix-spec#2491](https://github.com/matrix-org/matrix-spec/issues/2491) and
  [matrix-spec#2492](https://github.com/matrix-org/matrix-spec/issues/2492):
  proposals to move Olm's handshake to PQXDH. Megolm and the Olm ratchet need
  separate work.
- [vodozemac#120](https://github.com/matrix-org/vodozemac/pull/120): prototype
  PQXDH in the crypto library Element uses. Not merged or specified.

## Regression check

`pq-check/` runs a daily CronJob (`matrix-pq-check`) in the pinned Synapse
image. It opens TLS connections with a context from Twisted's
`CertificateOptions` (what Synapse's federation client uses) and reads the
negotiated group:

- `matrix.white.fm`, `white.fm`, `element.white.fm` must negotiate
  `X25519MLKEM768`, or the job fails.
- `matrix-federation.matrix.org` and `matrix.org` are logged as `WARN` only,
  because a remote server dropping ML-KEM isn't our regression.

A failed run fires `CronJobIterationFailed`; no success in a day fires
`CronJobNotSucceedingIn24h` (both in `observability/observability/02-config-prometheus.yaml`).
To run it now and read the result:

```sh
kubectl -n matrix create job --from=cronjob/matrix-pq-check pq-check-manual
kubectl -n matrix wait --for=condition=complete job/pq-check-manual --timeout=120s
kubectl -n matrix logs job/pq-check-manual
kubectl -n matrix delete job pq-check-manual
```

If it fails after an image bump, check which side regressed: run
`openssl s_client -connect matrix.white.fm:443 -groups X25519MLKEM768 -brief`
from a machine with OpenSSL 3.5+. If that negotiates the group, the Synapse
image (Twisted, pyOpenSSL or `cryptography`) changed; if not, look at Envoy.
