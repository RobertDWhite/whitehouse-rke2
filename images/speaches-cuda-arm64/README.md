# speaches-cuda-arm64

Upstream speaches with CTranslate2 rebuilt for CUDA on arm64, so faster-whisper
can use the GB10 (rke2-node-10, compute capability 12.1). Deployed as
`apps/ai/riffado/50-speaches-deployment.yaml`.

Upstream's arm64 image installs the PyPI `ctranslate2` wheel, which is CPU-only
on aarch64. This Dockerfile:

1. compiles libctranslate2 4.9.4 in `nvidia/cuda:12.9.0-cudnn-devel-ubuntu24.04`
   with CUDA + cuDNN for `sm_121`, cuBLAS loaded at run time, and Ruy/OpenBLAS
   for the CPU fallback;
2. compiles the Python binding against the speaches venv's own interpreter;
3. copies both into upstream's image (CUDA 12.9 / cuDNN 9 runtime, unchanged).

## Build

There is only one arm64 node. Build on a BuildKit pod there, with the `dedicated=llm`
toleration (which also exempts it from `keep-general-pods-off-node-10`):

```sh
kubectl create ns image-build
kubectl label ns image-build linkerd.io/inject=disabled
docker buildx create --name k8s-arm --driver kubernetes --platform linux/arm64 \
  --driver-opt 'namespace=image-build,rootless=true,nodeselector=kubernetes.io/arch=arm64,requests.cpu=2,requests.memory=4Gi,limits.cpu=8,limits.memory=12Gi' \
  --driver-opt '"tolerations=key=dedicated,value=llm,effect=NoSchedule"'
docker buildx build --builder k8s-arm --platform linux/arm64 --push \
  -t registry.internal.white.fm/speaches:<speaches>-cuda-ct2-<ct2>-sm121 images/speaches-cuda-arm64
docker buildx rm k8s-arm && kubectl delete ns image-build
```

Then pin `newTag` and the digest for `registry.internal.white.fm/speaches` in
`apps/ai/riffado/kustomization.yaml`. Get the digest with
`curl -sI -H 'Accept: application/vnd.oci.image.manifest.v1+json' https://registry.internal.white.fm/v2/speaches/manifests/<tag>`.

When Renovate moves `ghcr.io/speaches-ai/speaches` (still used by the
`fetch-model` init container), update `SPEACHES_IMAGE` here and rebuild.

## Check

```sh
kubectl -n riffado exec deploy/speaches -c speaches -- \
  python -c "import ctranslate2; print(ctranslate2.__version__, ctranslate2.get_cuda_device_count())"
```

It should print `4.9.4 1`. The startup log should show the model loading with
`device=cuda`.
