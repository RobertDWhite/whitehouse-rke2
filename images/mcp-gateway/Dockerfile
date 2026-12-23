# mcp-gateway: mcpproxy plus the stdio MCP servers it runs, everything pinned and
# checksum-verified at build time, so the running pod never downloads packages.
# Upstreams that are already HTTP services in the cluster are not in the image.
ARG PYTHON=python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

FROM ${PYTHON} AS fetch
ARG MCPPROXY_VERSION=0.77.0
ARG MCPPROXY_SHA256=c9dc970e24988d893236444f789a3775cbcaa139108d5b87825627521e16ff06
ARG K8S_MCP_VERSION=v0.2.0
ARG K8S_MCP_SHA256=cac9b4475bc94d2ba40041b9c1fc828459ad8bbc77c8b1d3804f4ed6a3ef2e61
ARG GRAFANA_MCP_VERSION=v2.7.0
ARG GRAFANA_MCP_SHA256=7effe16905cfae78590bea387109fe26cfc0a1d03e79ad2dd260f8b1f0ab9025
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /dl
RUN curl -fsSLo mcpproxy.tgz "https://github.com/smart-mcp-proxy/mcpproxy-go/releases/download/v${MCPPROXY_VERSION}/mcpproxy-${MCPPROXY_VERSION}-linux-amd64.tar.gz" \
 && echo "${MCPPROXY_SHA256}  mcpproxy.tgz" | sha256sum -c - \
 && tar xzf mcpproxy.tgz mcpproxy \
 && curl -fsSLo kubernetes-mcp-server "https://github.com/containers/kubernetes-mcp-server/releases/download/${K8S_MCP_VERSION}/kubernetes-mcp-server-linux-amd64" \
 && echo "${K8S_MCP_SHA256}  kubernetes-mcp-server" | sha256sum -c - \
 && curl -fsSLo grafana.tgz "https://github.com/grafana/mcp-grafana/releases/download/${GRAFANA_MCP_VERSION}/mcp-grafana_Linux_x86_64.tar.gz" \
 && echo "${GRAFANA_MCP_SHA256}  grafana.tgz" | sha256sum -c - \
 && tar xzf grafana.tgz mcp-grafana \
 && chmod 0755 mcpproxy kubernetes-mcp-server mcp-grafana

FROM ${PYTHON} AS py
ARG HA_MCP_VERSION=9.5.0
ARG UNIFI_MCP_VERSION=0.23.1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/ha-mcp && /opt/ha-mcp/bin/pip install "ha-mcp==${HA_MCP_VERSION}" \
 && python -m venv /opt/unifi-mcp && /opt/unifi-mcp/bin/pip install "unifi-network-mcp==${UNIFI_MCP_VERSION}"

FROM ${PYTHON}
COPY --from=fetch /dl/mcpproxy /dl/kubernetes-mcp-server /dl/mcp-grafana /usr/local/bin/
COPY --from=py /opt/ha-mcp /opt/ha-mcp
COPY --from=py /opt/unifi-mcp /opt/unifi-mcp
RUN useradd --system --uid 65532 --home-dir /data --shell /usr/sbin/nologin mcp
ENV DO_NOT_TRACK=1 MCPPROXY_TELEMETRY=false MCPPROXY_DISABLE_AUTO_UPDATE=true HOME=/data
USER 65532:65532
WORKDIR /data
EXPOSE 8080
ENTRYPOINT ["mcpproxy"]
CMD ["serve", "--config", "/data/mcp_config.json", "--data-dir", "/data"]
