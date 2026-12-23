# zeroclaw image

Built from upstream source by `build.sh`, not pulled from ghcr. The script
fetches the pinned commit, checks it, and runs upstream's own `Dockerfile`
(`release` target, distroless, uid 65534) with a minimal Cargo feature set:

```
agent-runtime, channel-matrix, gateway, observability-prometheus, schema-export
```

Left out compared with upstream's image: every SaaS tool (`tools-saas`), the
coding-CLI bridges (`tools-coding-cli`), `tools-external`, ACP, and all channels
other than Matrix.

In-cluster build (Docker Desktop not needed):

```sh
kubectl create ns image-build
docker buildx create --name zc-builder --driver kubernetes --platform linux/amd64 \
  --driver-opt namespace=image-build,rootless=true,nodeselector=kubernetes.io/hostname=rke2-node-14,requests.cpu=4,requests.memory=4Gi,limits.cpu=24,limits.memory=16Gi
images/zeroclaw/build.sh zc-builder
docker buildx rm zc-builder && kubectl delete ns image-build
```

Then pin the pushed tag and digest in `apps/ai/zeroclaw/kustomization.yaml`.
