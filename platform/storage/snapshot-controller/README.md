# snapshot-controller (retired)

RKE2 ships its own snapshot controller: the `rke2-snapshot-controller` Helm
chart in `kube-system`, which runs with leader election. This directory used
to deploy a second copy, `k8s.gcr.io/sig-storage/snapshot-controller:v4.0.0`,
into `default` with `--leader-election=false`, so two controllers reconciled
every VolumeSnapshot.

The manifests are gone. The `snapshot-controller` Application sets
`allowEmpty: true` so Argo CD can prune the StatefulSet and its RBAC from an
empty directory. Once that prune has happened, delete the Application
(`argo-cd/applications/snapshot-controller-app.yaml`), its ApplicationSet
config (`argo-cd/app-configs/platform/snapshot-controller.yaml`) and this
directory.
