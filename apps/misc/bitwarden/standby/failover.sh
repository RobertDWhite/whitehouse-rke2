#!/bin/sh
# Bitwarden standby control, run on the NAS as root (sudo).
#   failover.sh start [archive]  restore the newest cluster archive (or the one
#                                given) and start the standby
#   failover.sh stop             stop the standby (take a backup first if it
#                                was used: see README "Failing back")
#   failover.sh status           container state and newest archive age
set -eu
cd "$(dirname "$0")"
DOCKER=/usr/local/bin/docker
APP=/volume1/docker/appdata/bitwarden-standby
CLUSTER=/volume1/longhorn-backups/bitwarden
newest() { ls -1t "$CLUSTER"/backups/bitwarden-lite_*.tar.gz 2>/dev/null | head -1; }

case "${1:-status}" in
  start)
    archive=${2:-$(newest)}
    [ -n "$archive" ] && [ -f "$archive" ] || { echo "no archive found in $CLUSTER/backups" >&2; exit 1; }
    echo "restoring $archive"
    $DOCKER compose stop bitwarden >/dev/null 2>&1 || true
    mkdir -p "$APP/config" "$APP/logs" "$APP/backups"
    chown -R 999:999 "$APP"
    # restore-db.sh takes the path as the container sees it
    $DOCKER compose run --rm --no-deps --entrypoint /restore-db.sh bitwarden \
      "/cluster-backups/$(basename "$archive")" --clean --yes
    # the cluster terminates TLS at the gateway; here Lite serves it itself
    install -o 999 -g 999 -m 600 "$CLUSTER/tls/ssl.crt" "$APP/config/ssl.crt"
    install -o 999 -g 999 -m 600 "$CLUSTER/tls/ssl.key" "$APP/config/ssl.key"
    $DOCKER compose up -d bitwarden
    echo "started: https://vault.internal.white.fm at 10.100.1.26 once DNS points there"
    ;;
  stop)
    $DOCKER compose stop bitwarden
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
