# Velociraptor

Live hunting and incident response across every node, and through
`/proc/<pid>/root`, every container's filesystem. It complements the detectors
(Falco, Kubescape, Tetragon): when one of them alerts, Velociraptor answers
"what else is on this node or in this pod, right now?"

- GUI: https://velociraptor.internal.white.fm (LAN and tailnet only). User
  `robert`; the password is in `12-secret-admin.sops.yaml`:
  `sops -d security/velociraptor/12-secret-admin.sops.yaml | yq '.data.password' | base64 -d`
  The user comes from `GUI.initial_users` in the server config, created on
  first start against an empty datastore.
- Server: `velociraptor-server` Deployment, datastore on the encrypted
  `velociraptor-data` volume (kept off node-50). Meshed for the GUI; the
  client frontend (8000) skips the proxy because clients are on the host
  network and the channel already carries Velociraptor's own TLS, pinned to the
  CA in the server config.
- Clients: `velociraptor-client` DaemonSet on every node, privileged, host PID
  and network, host root read-only at `/host`. Each node's client ID lives in
  `/var/lib/velociraptor-client` on the host, so restarts keep the same client.

## Using it

Host files are under `/host` (for example `/host/etc/passwd`); a container's
files are under `/proc/<pid>/root` of any of its processes. Useful starting
artifacts: `Linux.Sys.Pslist`, `Linux.Search.FileFinder` (globs under `/host`),
`Linux.Sys.Users`, `Linux.Ssh.AuthorizedKeys`, `Linux.Syslog.SSHLogin`,
`Generic.Detection.Yara.Glob`. Hunt across all six nodes from the Hunt Manager.

## Secrets

`10-secret-server-config.sops.yaml` holds the full server config, including
the CA private key and frontend certificate. `11-secret-client-config.sops.yaml`
holds the client config (CA certificate, nonce, server URL). Rotating the CA
means regenerating both and restarting every client; clients enrolled under the
old CA can't reconnect.

## Upgrades

Rebuild the image (see `images/velociraptor/README.md`), update the digest in
`kustomization.yaml`. Server and clients share the image, so one sync upgrades
both.
