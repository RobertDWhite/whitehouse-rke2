# syntax=docker.io/docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
#
# Technitium DNS Server on a post-quantum-capable OS layer.
#
# Upstream's image (technitium/dns-server) is built on .NET 10 / Ubuntu 24.04,
# whose OpenSSL 3.0 has no ML-KEM, so its TLS (DoT, DoH, web 53443) can only do
# classical X25519/ECDHE key exchange. .NET on Linux delegates TLS to the
# system OpenSSL, and OpenSSL >= 3.5 offers the hybrid X25519MLKEM768 group by
# default, so swapping the OS layer is enough: no code or config change.
#
# What differs from upstream:
#   - base image: dotnet/aspnet 10.0.x-resolute (Ubuntu 26.04) instead of
#     10.0 (Ubuntu 24.04), and the matching Microsoft repo for libmsquic.
#   - nothing else. /opt/technitium/dns is copied byte-for-byte from the
#     pinned upstream release image, and the entrypoint, CMD, ports and the
#     extra packages (libmsquic, dnsutils, iputils-ping, curl) mirror
#     upstream's Dockerfile:
#     https://github.com/TechnitiumSoftware/DnsServer/blob/master/Dockerfile
#
# Upgrading: bump the upstream tag + digest below (and the base when .NET
# patches), rebuild multi-arch, repin the digest in ../kustomization.yaml.

FROM technitium/dns-server:15.6.2@sha256:eb48ac5c135f4ab936b536f74f853d53e15ab39ef37fdbc9598a089b90d9f245 AS upstream

FROM mcr.microsoft.com/dotnet/aspnet:11.0.1-resolute@sha256:7307feb1b08419ff3d001b9f0280fbc090f5ec31f8de3caddac5b460e9e284a9

ADD --link https://packages.microsoft.com/config/ubuntu/26.04/packages-microsoft-prod.deb /
RUN <<HEREDOC
  set -eu
  dpkg -i packages-microsoft-prod.deb && rm packages-microsoft-prod.deb
  apt-get update
  apt-get upgrade -y --no-install-recommends
  apt-get install -y --no-install-recommends libmsquic dnsutils iputils-ping curl ca-certificates
  apt-get clean -y && rm -rf /var/lib/apt/lists/*
  mkdir -p /etc/dns
  # Fail the build if the OS OpenSSL can't do ML-KEM (the whole point).
  openssl list -kem-algorithms 2>/dev/null | grep -qi mlkem || {
    echo "system OpenSSL lacks ML-KEM" >&2; exit 1; }
HEREDOC

WORKDIR /opt/technitium/dns
COPY --link --from=upstream /opt/technitium/dns /opt/technitium/dns

ENTRYPOINT ["/usr/bin/dotnet", "/opt/technitium/dns/DnsServerApp.dll"]
CMD ["/etc/dns"]

EXPOSE 53/udp 53/tcp 853/udp 853/tcp 443/udp 443/tcp 80/tcp 8053/tcp 5380/tcp 53443/tcp 67/udp

LABEL org.opencontainers.image.title="Technitium DNS Server (PQ base)"
LABEL org.opencontainers.image.version=15.6.2
LABEL org.opencontainers.image.source="https://github.com/TechnitiumSoftware/DnsServer"
LABEL org.opencontainers.image.description="Upstream Technitium 15.6.2 binaries on dotnet/aspnet 10 resolute (OpenSSL >= 3.5, hybrid ML-KEM TLS)"
