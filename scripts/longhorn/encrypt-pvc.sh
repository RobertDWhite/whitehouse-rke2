#!/usr/bin/env bash
# Move one PVC onto the longhorn-encrypted class, keeping its name.
#
#   encrypt-pvc.sh <namespace> <pvc> <argo-app> <kind/name>...
#
# <kind/name>... are every workload that mounts the PVC, plus any that should stop
# with it. List clients first and the database last: they stop in that order and
# start in reverse. Pass cronjob/<name> to suspend a CronJob that mounts it.
# Finished pods that mount the PVC are deleted, they block releasing the claim.
# The Argo app is paused with skip-reconcile meanwhile ("-" for
# no app, "a,b" when a second app owns the PVC manifest).
# The old PV is set to Retain and left Released, so the old volume survives.
# Rollback: scale down, delete the PVC, clear the old PV's claimRef, recreate the
# PVC with spec.volumeName set to the old PV.
#
# After it finishes, set storageClassName: longhorn-encrypted in the PVC manifest.
# StatefulSet volumeClaimTemplates are immutable and can stay as they are.
# COPY_MINUTES (default 30) limits the copy; raise it for volumes with many small files.
set -Eeuo pipefail # -E: the ERR trap must also fire inside k()
ns=$1 pvc=$2 app=$3; shift 3
# Retry for up to 10 minutes when the API can't be reached at all (nothing was sent, so
# a retry is safe). Without this a network blip leaves the app stopped.
kc() {
  local i in='' err rc; case " $* " in *" -f - "*) in=$(cat) ;; esac
  err=$(mktemp)
  for i in $(seq "${KC_TRIES:-200}"); do
    rc=0; if [ -n "$in" ]; then kubectl "$@" <<<"$in" 2>"$err" || rc=$?; else kubectl "$@" </dev/null 2>"$err" || rc=$?; fi
    [ $rc != 0 ] && grep -qE "dial tcp|connection to the server .* was refused" "$err" || break
    [ "$i" = 1 ] && printf 'API unreachable, retrying\n' >&2; sleep 3
  done
  cat "$err" >&2; rm -f "$err"; return $rc
}
k() { kc --request-timeout=60s "$@"; }
say() { printf '%s %s\n' "$(date +%T)" "$*"; }
image=docker.io/library/debian:12-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
affinity="affinity: {nodeAffinity: {requiredDuringSchedulingIgnoredDuringExecution: {nodeSelectorTerms: [{matchExpressions: [{key: kubernetes.io/hostname, operator: NotIn, values: [rke2-node-14, rke2-node-50]}]}]}}}"
# Reusing a volume while it is still detaching can leave Kubernetes believing it is
# attached when Longhorn has it detached; the next pod then never starts.
# detached <pv> <volume>. Longhorn may keep a volume attached for its own rebuild; that
# does not block the next pod, only a leftover CSI or share manager (ReadWriteMany) attachment does.
detached() {
  local i va csi st
  for i in $(seq 60); do
    va=$(k get volumeattachments -o json | jq --arg v "$1" '[.items[]|select(.spec.source.persistentVolumeName==$v)]|length')
    st=$(k -n longhorn-system get volumes.longhorn.io "$2" -o jsonpath='{.status.state}')
    csi=$(k -n longhorn-system get volumeattachments.longhorn.io "$2" -o json | jq '[.spec.attachmentTickets[]?|select(.type=="csi-attacher" or .type=="share-manager-controller")]|length')
    [ "$va$csi" = 00 ] && [[ $st = detached || $st = attached ]] && return 0; sleep 3
  done
  say "volume $1 did not detach"; return 1
}
new="$pvc-enc" job="encrypt-$(printf %s "$pvc" | cut -c1-40)"

j=$(k -n "$ns" get pvc "$pvc" -o json)
[ "$(jq -r .spec.storageClassName <<<"$j")" != longhorn-encrypted ] || { say "already encrypted"; exit 0; }
oldpv=$(jq -r .spec.volumeName <<<"$j"); size=$(jq -r .spec.resources.requests.storage <<<"$j")
mode=$(jq -r '.spec.accessModes|join(",")' <<<"$j")
case $mode in ReadWriteOnce|ReadWriteMany) ;; *) say "access mode $mode is not supported"; exit 1 ;; esac
vol=$(k get pv "$oldpv" -o jsonpath='{.spec.csi.volumeHandle}')
say "$ns/$pvc $size pv=$oldpv volume=$vol"

# Every pod using the claim must belong to a workload we scale.
users=$(k -n "$ns" get pods -o json | jq -r --arg c "$pvc" '.items[]|select(.status.phase=="Running" or .status.phase=="Pending")|select(any(.spec.volumes[]?;.persistentVolumeClaim.claimName==$c))|.metadata.name')
say "users: $(xargs <<<"$users")"

# Create and format the encrypted volume first: formatting can take minutes.
k -n "$ns" apply -f - >/dev/null <<Y
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: $new, namespace: $ns}
spec:
  accessModes: [$mode]
  storageClassName: longhorn-encrypted
  resources: {requests: {storage: $size}}
---
apiVersion: v1
kind: Pod
metadata: {name: $job-format, namespace: $ns, annotations: {linkerd.io/inject: disabled}, labels: {velero.io/exclude-from-backup: "true"}}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  $affinity
  containers: [{name: format, image: "$image", command: ["true"], volumeMounts: [{name: new, mountPath: /new}]}]
  volumes: [{name: new, persistentVolumeClaim: {claimName: $new}}]
Y
kc -n "$ns" wait "pod/$job-format" --for=jsonpath='{.status.phase}'=Succeeded --timeout=900s >/dev/null
k -n "$ns" delete pod "$job-format" --wait=true >/dev/null
newpv=$(k -n "$ns" get pvc "$new" -o jsonpath='{.spec.volumeName}')
detached "$newpv" "$newpv"
say "encrypted volume formatted"

declare -a reps=()
# setw kind/name value: replicas, or suspend for a CronJob
setw() { case $1 in cronjob/*) k -n "$ns" patch "$1" --type=merge -p "{\"spec\":{\"suspend\":$2}}" >/dev/null ;; *) k -n "$ns" scale "$1" --replicas="$2" >/dev/null ;; esac; }
getw() { case $1 in cronjob/*) k -n "$ns" get "$1" -o json | jq -r '.spec.suspend // false' ;; *) k -n "$ns" get "$1" -o jsonpath='{.spec.replicas}' ;; esac; }
restore() {
  for r in ${reps[@]+"${reps[@]}"}; do setw "${r%%=*}" "${r##*=}" || true; done
  [ "$app" = - ] || k -n argocd annotate application ${app//,/ } argocd.argoproj.io/skip-reconcile- >/dev/null || true
}
trap 'say "FAILED before the swap: original claim and volume untouched, starting the app again"; restore' ERR
# Pause Argo between syncs: a paused app never finishes a running sync, and one that was
# already queued (a push to main right before this) would restart the app mid-copy. So wait
# until the first app is idle, pause, and check it is still idle 20 s later.
busy() { k -n argocd get application "${app%%,*}" -o json | jq 'if .operation or .status.operationState.phase=="Running" then 1 else 0 end'; }
paused= tries=0
while [ "$app" != - ] && [ -z "$paused" ]; do
  while [ "$(busy)" = 1 ]; do
    [ $((tries+=1)) -le 180 ] || { say "Argo app ${app%%,*} is still syncing after 15 minutes"; false; }; sleep 5
  done
  k -n argocd annotate application ${app//,/ } argocd.argoproj.io/skip-reconcile=true --overwrite >/dev/null
  paused=1
  for _ in 1 2 3 4; do sleep 5; if [ "$(busy)" = 1 ]; then paused=; fi; done
  [ -n "$paused" ] || k -n argocd annotate application ${app//,/ } argocd.argoproj.io/skip-reconcile- >/dev/null
done
for w in "$@"; do
  v=$(getw "$w"); reps=("$w=$v" ${reps[@]+"${reps[@]}"})
  case $w in cronjob/*) setw "$w" true ;; *) setw "$w" 0 ;; esac
done
for _ in $(seq 60); do
  left=$(k -n "$ns" get pods -o json | jq -r --arg c "$pvc" '[.items[]|select(.status.phase!="Succeeded" and .status.phase!="Failed")|select(any(.spec.volumes[]?;.persistentVolumeClaim.claimName==$c))]|length')
  [ "$left" = 0 ] && break; sleep 5
done
[ "$left" = 0 ] || { say "pods still use the claim"; false; }
detached "$oldpv" "$vol"
# If Longhorn still holds the old volume (pending rebuild), copy on that node.
held=$(k -n longhorn-system get volumes.longhorn.io "$vol" -o jsonpath='{.spec.nodeID}')
copyon=$affinity
case $held in ''|rke2-node-14|rke2-node-50) ;; *) copyon="nodeSelector: {kubernetes.io/hostname: $held}" ;; esac
say "stopped${held:+, volume held on $held}"

k -n "$ns" apply -f - >/dev/null <<Y
apiVersion: batch/v1
kind: Job
metadata: {name: $job, namespace: $ns}
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      annotations: {linkerd.io/inject: disabled}
      labels: {velero.io/exclude-from-backup: "true"}
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      $copyon
      containers:
        - name: copy
          image: $image
          command: [sh, -ec]
          args:
            - |
              find /new -mindepth 1 -maxdepth 1 ! -name lost+found -exec rm -rf {} + # leftovers of a failed try
              cd /old; find . -mindepth 1 -maxdepth 1 ! -name lost+found -exec cp -a -t /new {} +
              chown --reference=/old /new; chmod --reference=/old /new
              # A new filesystem's lost+found is root-only, which fails backups that run as the app user.
              if [ -d /old/lost+found ]; then chown --reference=/old/lost+found /new/lost+found; chmod --reference=/old/lost+found /new/lost+found
              else rmdir /new/lost+found; fi; sync
              # Owner, mode, size, link target of everything, and a checksum of every file.
              list() { cd "\$1"; find . -path ./lost+found -prune -o ! -type d -printf '%p|%y|%u|%g|%m|%s|%l\n' -o -printf '%p|d|%u|%g|%m\n' | LC_ALL=C sort
                mkdir "\$2.d"; find . -path ./lost+found -prune -o -type f -print0 | xargs -0r -n 200 -P 8 sh -c 'd=\$1; shift; sha256sum -- "\$@" >"\$(mktemp "\$d/XXXXXXXX")"' sh "\$2.d"
                find "\$2.d" -type f -exec cat {} + | LC_ALL=C sort; }
              list /old /tmp/a >/tmp/a & pa=\$!; list /new /tmp/b >/tmp/b & pb=\$!; wait \$pa; wait \$pb
              [ "\$(cd /old; find . -path ./lost+found -prune -o -type f -printf x | wc -c)" = "\$(find /tmp/a.d -type f -exec cat {} + | wc -l)" ] || { echo "not every file was hashed"; exit 1; }
              cmp /tmp/a /tmp/b || { echo DIFFERENCES; diff /tmp/a /tmp/b | head -20; exit 1; }
              echo "verified files=\$(find /new -type f | wc -l) bytes=\$(du -sk /new | cut -f1)K"
          volumeMounts: [{name: old, mountPath: /old, readOnly: true}, {name: new, mountPath: /new}]
      volumes:
        - {name: old, persistentVolumeClaim: {claimName: $pvc}}
        - {name: new, persistentVolumeClaim: {claimName: $new}}
Y
started=
for _ in $(seq 80); do
  started=$(k -n "$ns" get pods -l "job-name=$job" -o json | jq -r '.items[].status.containerStatuses[]?.state|(.running//.terminated)//empty')
  [ -n "$started" ] && break; sleep 3
done
[ -n "$started" ] || { say "copy pod did not start in 4 minutes"; k -n "$ns" delete job "$job" >/dev/null; false; }
for _ in $(seq $((${COPY_MINUTES:-30} * 12))); do
  s=$(k -n "$ns" get job "$job" -o jsonpath='{.status.succeeded}/{.status.failed}')
  case $s in 1/*) break ;; */1) k -n "$ns" logs "job/$job" --tail=20; false ;; esac; sleep 5
done
[ "${s%%/*}" = 1 ] || { say "copy timed out"; false; }
say "$(k -n "$ns" logs "job/$job" --tail=1)"

[ "$(k -n longhorn-system get volumes.longhorn.io "$newpv" -o jsonpath='{.spec.encrypted}')" = true ] || { say "new volume is not encrypted"; false; }
k -n "$ns" delete job "$job" --wait=true >/dev/null
detached "$newpv" "$newpv"; detached "$oldpv" "$vol"

# Nothing may have started the app again since the copy.
for r in "${reps[@]}"; do case $r in cronjob/*) continue ;; esac
  [ "$(getw "${r%%=*}")" = 0 ] || { say "${r%%=*} was scaled up during the copy"; false; }; done

# Swap (the claim is created, not applied: a last-applied volumeName makes Argo try to
# remove it). Both PVs are Retain from here on.
k patch pv "$oldpv" --type=merge -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}' >/dev/null
[ "$(k get pv "$newpv" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}')" = Retain ]
[ "$(k get pv "$oldpv" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}')" = Retain ]
# From here a restart could create an empty claim (StatefulSet template, Argo), so on
# failure leave everything stopped and paused.
trap 'say "FAILED during the swap: app left stopped and Argo paused. Old data: PV $oldpv. Encrypted copy: PV $newpv. Bind $ns/$pvc to one of them, then scale: ${reps[*]}"' ERR
k label pv "$oldpv" pre-encryption="$ns.$pvc" --overwrite >/dev/null
done_pods=$(k -n "$ns" get pods -o json | jq -r --arg c "$pvc" '.items[]|select(.status.phase=="Succeeded" or .status.phase=="Failed")|select(any(.spec.volumes[]?;.persistentVolumeClaim.claimName==$c))|.metadata.name')
[ -z "$done_pods" ] || k -n "$ns" delete pod $done_pods >/dev/null
kc -n "$ns" delete pvc "$new" "$pvc" --wait=true --timeout=120s >/dev/null
[ -z "${TEST_FAIL_SWAP:-}" ]
k patch pv "$newpv" --type=json -p '[{"op":"remove","path":"/spec/claimRef"}]' >/dev/null
jq --arg v "$newpv" '{apiVersion,kind,metadata:{name:.metadata.name,namespace:.metadata.namespace,labels:.metadata.labels,annotations:((.metadata.annotations//{})|with_entries(select(.key|test("^(pv.kubernetes.io|volume.|kubectl.)")|not)))},spec:{accessModes:.spec.accessModes,resources:.spec.resources,storageClassName:"longhorn-encrypted",volumeName:$v}}' <<<"$j" | k create -f - >/dev/null
for _ in $(seq 30); do [ "$(k -n "$ns" get pvc "$pvc" -o jsonpath='{.status.phase}')" = Bound ] && break; sleep 2; done
[ "$(k -n "$ns" get pvc "$pvc" -o jsonpath='{.status.phase}')" = Bound ]
trap - ERR
say "swapped to $newpv (old PV $oldpv kept)"
for r in "${reps[@]}"; do setw "${r%%=*}" "${r##*=}"; done
for r in "${reps[@]}"; do case $r in cronjob/*) continue ;; esac; kc -n "$ns" rollout status "${r%%=*}" --timeout=600s 2>&1 | tail -1; done
say "done. Argo app $app is still paused; put storageClassName in git, then remove argocd.argoproj.io/skip-reconcile"
