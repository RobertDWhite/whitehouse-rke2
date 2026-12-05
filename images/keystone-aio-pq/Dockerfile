# syntax=docker/dockerfile:1.10
# Keystone all-in-one (virtual AI Key + Find Anything PostgreSQL), rebuilt from the
# pinned upstream v0.1.7 commit with PostgreSQL 18 instead of 17. PostgreSQL 17 forces
# one ECDH curve (prime256v1) through ssl_ecdh_curve; 18's ssl_groups accepts the
# hybrid post-quantum group, which Protect uses for Find Anything on TCP 5432.
# Upstream's 0.1.7 keystone-aio image was also published without an amd64 build.

FROM scratch AS src
# seeARMS/keystone tag v0.1.7
ADD https://github.com/seeARMS/keystone.git#05c5de70e377ec29c6b3874b0ec3a1b478966fbf /

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# PGDG signing key: B97B 0AFC AA1A 47F0 44F2  44A0 7FCC 7D46 ACCC 4CF8
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && gpg --show-keys --with-colons /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        | grep -q '^fpr:::::::::B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8:' \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
        >/etc/apt/sources.list.d/pgdg.list \
    && mkdir -p /etc/postgresql-common/createcluster.d \
    && echo "create_main_cluster = false" >/etc/postgresql-common/createcluster.d/keystone.conf \
    && apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        mesa-va-drivers \
        libcap2-bin \
        openssl \
        tini \
        postgresql-18 \
        postgresql-18-pgvector \
    && apt-get purge -y --auto-remove curl gnupg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 keystone \
    && useradd --system --uid 10001 --gid keystone --home-dir /data/state --no-create-home --shell /usr/sbin/nologin keystone \
    && python3 -c 'import ssl, sys; print(ssl.OPENSSL_VERSION); sys.exit(ssl.OPENSSL_VERSION_INFO < (3, 5))'

WORKDIR /app
COPY --from=src /pyproject.toml /LICENSE /NOTICE /README.md /config.example.yaml ./
COPY --from=src /src/ ./src/
COPY --from=src /docker/init-protect-db.sql /docker/aio-entrypoint.sh ./docker/
COPY patches/aiport_rtsps.py /tmp/aiport_rtsps.py
RUN python3 /tmp/aiport_rtsps.py src/keystone/aiport.py && rm /tmp/aiport_rtsps.py \
    && pip install --no-cache-dir ".[mqtt]"

# The entrypoint starts PostgreSQL as `postgres -D "$PGDATA"`; this wrapper comes first
# on PATH and pins the listener to X25519MLKEM768 over TLS 1.3. initdb and pg_ctl find
# the real binary in their own directory.
COPY --chmod=755 postgres-pq.sh /usr/local/lib/keystone-pq/bin/postgres

ENV PATH=/usr/local/lib/keystone-pq/bin:/usr/lib/postgresql/18/bin:$PATH \
    PGDATA=/data/postgres \
    KEYSTONE_CONFIG=/data/config.yaml \
    KEYSTONE_STATE_DIR=/data/state \
    KEYSTONE_DEVICE_SYNC_POSTGRES_PASSWORD=true \
    KEYSTONE_DEVICE_POSTGRES_ADMIN_URL="postgresql:///postgres?host=/run/postgresql"

VOLUME ["/data"]
EXPOSE 443 5432 8080 8088 10001/udp

ENTRYPOINT ["tini", "--", "/app/docker/aio-entrypoint.sh"]
