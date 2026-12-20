FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

ARG MISP_DASHBOARD_REF=3c1125083aba83ea1ba049dfed625a2798a8878d

# git/curl are only needed to fetch the source and GeoLite DB; they are purged
# afterwards so they (and git's perl dependency) don't ship in the image.
RUN set -eux; \
    apt-get update; \
    apt-get upgrade -y --no-install-recommends; \
    apt-get install -y --no-install-recommends git ca-certificates curl; \
    git clone https://github.com/MISP/MISP-Dashboard.git /opt/MISP-Dashboard; \
    cd /opt/MISP-Dashboard; \
    git checkout "${MISP_DASHBOARD_REF}"; \
    pip install --no-cache-dir -r requirements.txt; \
    pip install --no-cache-dir --upgrade "certifi>=2026.10.18"; \
    mkdir -p /opt/MISP-Dashboard/logs /opt/MISP-Dashboard/data/GeoLite2-City; \
    curl -fsSL https://raw.githubusercontent.com/P3TERX/GeoLite.mmdb/download/GeoLite2-City.mmdb \
      -o /opt/MISP-Dashboard/data/GeoLite2-City/GeoLite2-City.mmdb; \
    rm -rf /opt/MISP-Dashboard/.git; \
    apt-get purge -y --auto-remove git curl; \
    rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

WORKDIR /opt/MISP-Dashboard
ENTRYPOINT ["/entrypoint.sh"]
