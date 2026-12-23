# Break-glass secrets

The password manager (`apps/misc/bitwarden`) runs on this cluster, so it cannot
hold the secrets needed to repair the cluster. Those live in a separate, offline
KeePassXC database instead.

## The file

- `break-glass.kdbx`, KDBX 4: AES-256, **Argon2id** (256 MiB, 8 iterations,
  4 lanes), unlocked by a passphrase that is memorized and not written down
  anywhere digital.
- Symmetric cryptography only, so there is no public-key step for a quantum
  attacker to target.
- Copies: the admin Mac, the NAS home folder, and a USB stick kept offline. The
  Mac and NAS copies are convenience; the USB copy is the one that survives both.

## What it holds

| Entry | Why |
| --- | --- |
| SOPS age identity | Decrypts every `*.sops.yaml` here and in the node playbook repo |
| 1Password service-account token | Read access to the infrastructure vault (node SSH key, NAS item) |
| Node SSH key | Reach the RKE2 nodes without 1Password |
| NAS account and SSH key | Run the Bitwarden standby; reach the NFS backups |
| Bitwarden installation ID and key | Rebuild the vault server anywhere |
| Cluster kubeconfig | Admin access to the API server |

## Using it

Open it with KeePassXC (desktop) or KeePassium/Strongbox (iOS).
`keepassxc-cli` works too:

```sh
keepassxc-cli ls -R break-glass.kdbx
keepassxc-cli attachment-export break-glass.kdbx "Cluster break-glass/SOPS age key (whitehouse-rke2)" keys.txt ./keys.txt
```

## Keeping it current

Update the file whenever one of these secrets rotates (age key, SA token, node
key, NAS password, kubeconfig), then replace the NAS and USB copies. Check the
USB copy opens at least once a quarter.
