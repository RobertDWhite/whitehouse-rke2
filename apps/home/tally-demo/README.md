# tally-demo

Public, read-only showcase of the Tally web dashboard at https://tally-demo.white.fm.

- Dedicated `tally-demo` image from the `demo-mode` branch, run with `TALLY_DEMO=1` (code: `backend/internal/api/demo.go`
  in RobertDWhite/tally). Every visitor is the owner of a made-up household; every write
  returns 403; there is no sign-in.
- **No real data.** The server wipes and re-seeds Postgres with generated data at start-up
  and nightly (03:30 America/New_York), so dates stay current. The account roster mirrors
  the kinds of cards and accounts the real household has; names, balances, merchants and
  people are invented.
- Postgres is a native sidecar listening on 127.0.0.1 with an emptyDir: a new pod is a
  fresh demo. No PVC, no backups, nothing worth keeping.
- Network: ingress only from Envoy; no egress at all (plus the Linkerd siblings in
  `platform/networking/linkerd-mesh/netpol/tally-demo.sops.yaml`). No Plaid, LLM, IMAP,
  push or quote traffic: quote charts are synthesized from the seeded prices.
- Public route: `50-httproute-public.yaml` + the cloudflared ingress entry. The host is a
  single label because Cloudflare Universal SSL doesn't cover `demo.tally.white.fm`.
- To update, merge Tally `main` into `demo-mode`, verify the seeded data and write denial,
  then build the demo backend and pin its tag and digest in `kustomization.yaml`.
  Do not substitute the private backend image: it lacks the demo startup path.
