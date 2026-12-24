# Velociraptor (server and client) from the upstream release binaries.
# Upstream publishes no container image. Each architecture's binary is pinned
# by the sha256 GitHub records for the release asset.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
ARG VERSION=0.77.6
ARG TARGETARCH
ARG SHA256_amd64=6ee4889530aa4fff2d333e6908d0fa67b72c40f6a95782d4d7721dd25c3fea49
ARG SHA256_arm64=2249b5313b2f945465ce459159181d08839f760baa26f87900c79cb56b7744c2
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    case "$TARGETARCH" in amd64) sum="$SHA256_amd64" ;; arm64) sum="$SHA256_arm64" ;; *) exit 1 ;; esac; \
    curl -fsSL -o /tmp/v.gz "https://github.com/Velocidex/velociraptor/releases/download/v${VERSION}/velociraptor-v${VERSION}-linux-${TARGETARCH}.gz"; \
    echo "${sum}  /tmp/v.gz" | sha256sum -c -; \
    gunzip -c /tmp/v.gz > /usr/local/bin/velociraptor; \
    chmod 0755 /usr/local/bin/velociraptor; \
    rm /tmp/v.gz; \
    apt-get purge -y curl; apt-get autoremove -y; rm -rf /var/lib/apt/lists/*; \
    /usr/local/bin/velociraptor version
ENTRYPOINT ["/usr/local/bin/velociraptor"]
