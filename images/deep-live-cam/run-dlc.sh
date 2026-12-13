#!/bin/sh
# Wait for the X server, then start the GUI. supervisord restarts it if it exits,
# so closing the window just brings a fresh instance back.
export HOME=/data/home
for _ in $(seq 1 50); do xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 && break; sleep 0.2; done
cd /app
exec python run.py --execution-provider cuda --max-memory "${DLC_MAX_MEMORY:-24}" ${DLC_EXTRA_ARGS:-}
