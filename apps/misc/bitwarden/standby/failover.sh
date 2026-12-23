#!/bin/sh
# Vaultwarden standby control, run on the NAS as root (sudo).
#   failover.sh start [archive]  restore the newest cluster archive (or the one
#                                given) and start the standby
#   failover.sh stop             stop the standby (see README "Failing back"
#                                if it was used)
#   failover.sh status           container state and newest archive age
set -eu
cd "$(dirname "$0")"
DOCKER=/usr/local/bin/docker
DATA=/volume1/docker/appdata/bitwarden-standby/data
CLUSTER=/volume1/longhorn-backups/bitwarden
newest() { ls -1t "$CLUSTER"/backups/vaultwarden_*.tar.gz 2>/dev/null | head -1; }

case "${1:-status}" in
  start)
    archive=${2:-$(newest)}
    [ -n "$archive" ] && [ -f "$archive" ] || { echo "no archive found in $CLUSTER/backups" >&2; exit 1; }
    echo "restoring $archive"
    $DOCKER compose stop >/dev/null 2>&1 || true
    rm -rf "$DATA"
    mkdir -p "$DATA"
    tar -xzf "$archive" -C "$DATA"
    [ -f "$DATA/db.sqlite3" ] || { echo "archive has no db.sqlite3" >&2; exit 1; }
    # the cluster terminates TLS at the gateway; here Vaultwarden serves it itself
    install -m 600 "$CLUSTER/tls/ssl.crt" "$DATA/ssl.crt"
    install -m 600 "$CLUSTER/tls/ssl.key" "$DATA/ssl.key"
    chown -R 1000:1000 "$DATA"
    chmod 700 "$DATA"
    $DOCKER compose up -d
    echo "started: https://vault.internal.white.fm at 10.100.1.26 once DNS points there"
    ;;
  stop)
    $DOCKER compose stop
    ;;
  status)
    $DOCKER compose ps -a
    a=$(newest)
    if [ -n "$a" ]; then
      echo "newest cluster archive: $a ($(( ($(date +%s) - $(stat -c %Y "$a")) / 60 )) min old)"
    else
      echo "no cluster archives yet"
    fi
    if [ -f "$CLUSTER/tls/ssl.crt" ]; then
      echo "certificate: $(openssl x509 -noout -enddate -in "$CLUSTER/tls/ssl.crt")"
    fi
    ;;
  *)
    echo "usage: $0 start [archive] | stop | status" >&2; exit 2 ;;
esac
