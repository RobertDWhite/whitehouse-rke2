#!/usr/bin/env bash
# Build ZeroClaw from upstream source with a minimal feature set and push it to
# the internal registry. No upstream image is used: the binary is compiled here
# from a pinned commit, with every SaaS tool, cloud channel and coding-CLI bridge
# left out (see FEATURES below and README.md).
#
# Usage: images/zeroclaw/build.sh [builder]
#   builder: a docker buildx builder name (default: the current one). For an
#   in-cluster build, see README.md.
set -euo pipefail

VERSION=v0.9.1
COMMIT=3dfe4a2932fcca1ba14b29137ecfdab5639ba048
REPO=https://github.com/zeroclaw-labs/zeroclaw.git
IMAGE=registry.internal.white.fm/zeroclaw
# Runtime base. Upstream pins an older distroless digest; use a current one so
# glibc/OpenSSL fixes land. Refresh it on every rebuild:
#   docker buildx imagetools inspect gcr.io/distroless/cc-debian13:nonroot
BASE=gcr.io/distroless/cc-debian13:nonroot@sha256:147226966a55b5d45e282d5c504872f2b0abcc2ef2a3a7eba44f8e175f872bdd

# agent loop + memory + MCP client (agent-runtime), Matrix, the generic webhook
# channel (iMessage via the BlueBubbles bridge), the gateway and its
# dashboard, Prometheus metrics, config schema export. Nothing else.
FEATURES="--no-default-features --features agent-runtime,channel-matrix,channel-webhook,gateway,observability-prometheus,schema-export"

BUILDER_ARGS=()
[[ -n "${1:-}" ]] && BUILDER_ARGS=(--builder "$1")

SRC=$(mktemp -d)
trap 'rm -rf "$SRC"' EXIT
git -C "$SRC" init -q
git -C "$SRC" remote add origin "$REPO"
git -C "$SRC" fetch -q --depth 1 origin "$COMMIT"
git -C "$SRC" checkout -q FETCH_HEAD
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$COMMIT" ]] || { echo "commit mismatch" >&2; exit 1; }

BASE_DIGEST=${BASE##*:}
# The tag names the feature set too, so a rebuild with other features never
# reuses an older tag.
TAG="$VERSION-${COMMIT:0:7}-min-webhook-base${BASE_DIGEST:0:8}"
docker buildx build "${BUILDER_ARGS[@]}" \
  --platform linux/amd64 \
  --target release \
  --build-arg ZEROCLAW_CARGO_FLAGS="$FEATURES" \
  --build-arg ZEROCLAW_BUILD_ID="$COMMIT" \
  --build-arg ZEROCLAW_BASE_DISTROLESS="$BASE" \
  --label org.opencontainers.image.source="$REPO" \
  --label org.opencontainers.image.revision="$COMMIT" \
  --label org.opencontainers.image.version="$VERSION" \
  -t "$IMAGE:$TAG" \
  --push "$SRC"

echo "pushed $IMAGE:$TAG"
