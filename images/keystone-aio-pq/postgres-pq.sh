#!/bin/sh
# Find Anything's PostgreSQL listener (TCP 5432, used by UniFi Protect) accepts only
# TLS 1.3 with the hybrid post-quantum key exchange. Both settings are needed:
# TLS 1.2 has no ML-KEM groups.
exec /usr/lib/postgresql/18/bin/postgres \
  -c ssl_groups=X25519MLKEM768 \
  -c ssl_min_protocol_version=TLSv1.3 \
  "$@"
