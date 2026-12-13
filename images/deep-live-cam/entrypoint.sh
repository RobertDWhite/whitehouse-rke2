#!/bin/sh
# /data is the PVC: models, insightface pack, input/output media, filebrowser db.
set -eu
mkdir -p /data/models /data/home /data/input /data/output /data/.state
export HOME=/data/home
# The app hard-codes <repo>/models; point it at the volume so weights survive restarts.
if [ ! -L /app/models ]; then
  cp -n /app/models/* /data/models/ 2>/dev/null || true
  rm -rf /app/models && ln -s /data/models /app/models
fi
if [ ! -f /data/.state/filebrowser.db ]; then
  filebrowser -d /data/.state/filebrowser.db config init --auth.method=noauth --baseURL /files >/dev/null
  filebrowser -d /data/.state/filebrowser.db users add admin "$(head -c 24 /dev/urandom | base64)" --perm.admin >/dev/null
fi
exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf
