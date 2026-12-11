# Forgejo encryption rollout

Status: replacement provisioned. Forgejo and its dump job still use
`forgejo-data`; no production files have moved.

## Choose the trust boundary

**Keep Forgejo browsing, diffs, and automation.** Keep Authentik sign-in and
repository permissions, move Forgejo to a dedicated LUKS volume with AES-256-XTS,
and encrypt recovery keys and portable backups with hybrid post-quantum `age`
(ML-KEM-768 + X25519). Forgejo and authorized service accounts can still read
the data. A cluster administrator with access to the unlocked workload can also
read it. Browser sign-in controls requests; it does not unlock disk blocks.

**Keep plaintext off the server.** Encrypt files or Git bundles on trusted
clients, hold the private keys outside the cluster, and push only ciphertext to
a new private repository. Authentik protects access to the ciphertext; client
keys control access to the files. Forgejo cannot show plaintext diffs, index
files, or serve plaintext to Brain. Plan separately for Git LFS objects and for
any plaintext copies already made.

## Existing copies

- The `forgejo-data` Longhorn volume reports `spec.encrypted: false` and has
  recent Longhorn backups. It contains the Git data, SQLite, and both the `data`
  and `config` volume subpaths used by the deployment.
- `forgejo-dump` writes ordinary `.tar.gz` archives and temporary data to
  Synology `Personal/Forgejo/dumps`. The job applies no archive encryption;
  this does not establish the NAS's underlying disk or share protection.
- Velero's `daily-critical` schedule has successfully moved a snapshot of
  `forgejo-data` to its Kopia repository. Kopia has its own key and restore path.
- `brain-nas-sync` separately writes `brain.git` and a checkout to the NAS.
  Inventory NAS snapshots, other mirrors, and downstream consumers before
  defining when plaintext copies have been retired.

## Migration that preserves Forgejo

The 20 GiB replacement is `forgejo-data-encrypted` in the `forgejo` namespace.
Its [storage manifests](../../../platform/storage/storage/forgejo/kustomization.yaml)
declare a dedicated Longhorn class with `Retain` and a SOPS-wrapped CSI unlock
secret. Keep that secret available for remount and restore; generating a new
value will not unlock an existing volume. Publish the storage configuration
through GitOps before changing either Forgejo mount. Argo CD self-heals the
current Deployment and CronJob against `main`. The original claim remains
declared and excluded from Argo pruning and application deletion for rollback.

The volume-only cutover leaves the existing NAS archive and Brain mirror
formats unchanged. The replacement is in Longhorn's default recurring backup
group. The original Velero CSI snapshot policy does not apply to the new
class; Velero falls back to file-system backup to Kopia. That is not a
crash-consistent snapshot of a live SQLite directory. Prefer the Longhorn
snapshot-based backup for volume recovery, and verify Velero restoration
separately before depending on it.

1. In the 1Password `RKE2` vault, verify the `Forgejo Longhorn volume unlock
   key` item matches the live CSI Secret and SOPS manifest. Verify the
   `kubernetes sops` hybrid recovery identity can decrypt that manifest
   independently. Confirm the LUKS mapping uses `aes-xts-plain64` and a
   512-bit XTS key pair. Prove that a recent source backup restores and keep
   the existing recovery paths.
2. In an approved maintenance window, quiesce Forgejo and its writers. Copy
   both PVC subpaths with ownership and permissions intact while SQLite is
   closed. Through GitOps, point the deployment and dump job at the new claim.
   Retain the old claim for rollback. If writes have resumed on the new claim,
   reconcile them before any rollback to avoid losing commits or database updates.
3. Before closing the window, verify Authentik sign-in, an authorized Git clone
   and push, denied anonymous web/API/Git reads, and Brain service-token access.
   Restore a backup taken from the new claim, then check the next scheduled
   backup. Retire the old claim, archives, and snapshots only through a
   separately approved retention or removal plan.

## Portable backup encryption

If separately approved, create a dedicated `age-keygen -pq` recovery identity
off-cluster and give the backup job only its public `age1pq1` recipient. Stream
`forgejo dump --type tar.gz --file -` into a pinned `age` build; keep `--tempdir`
on sized memory-backed or encrypted scratch. Publish the ciphertext atomically
only after both processes succeed. Never stage plaintext on the NAS.

Restore the encrypted dump on an isolated host. Require `mlkem768x25519` for
every recipient stanza; import and check the SQLite dump, and verify Git
history, LFS, attachments, and configuration. Kopia data and the Brain mirror
have separate protection and recovery paths.

## Verified before deployment

On December 10, 2026, an anonymous request to the Brain repository redirected
to login; its API and Git endpoints denied access. A disposable copy of the
deployed Forgejo 17.0.2 image streamed a synthetic dump into `age` 1.3.1. The
recovery identity recovered the Git content and SQL dump; an unrelated identity
and direct tar extraction both failed. A separate encrypted Git bundle also
cloned after local decryption. No production restore was tested.

On December 11, 2026, both items were verified from 1Password without
displaying either key. The replacement and a fresh restore of its synthetic
Longhorn backup mounted with LUKS2, `aes-xts-plain64`, and a 512-bit XTS key
pair. The restore recovered the expected marker. A Velero canary backup
uploaded the marker to Kopia using the fallback path; a successful Velero
restore of the new class is not established by that upload. Forgejo and its
dump job remained on the original claim.

References: [Longhorn 1.10.1 volume encryption](https://longhorn.io/docs/1.10.1/advanced-resources/security/volume-encryption/),
[cryptsetup XTS key sizing](https://gitlab.com/cryptsetup/cryptsetup/-/blob/main/FAQ.md),
and [age 1.3.1 hybrid recipient implementation](https://github.com/FiloSottile/age/blob/v1.3.1/pq.go).
