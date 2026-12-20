#!/usr/bin/env bash
# Run two successive stock Kodi processes against the same disposable profile.
set -euo pipefail
umask 077
export HOME=/home/kodi XDG_RUNTIME_DIR=/home/kodi/runtime XDG_CACHE_HOME=/home/kodi/.cache
export DISPLAY=:99 LIBGL_ALWAYS_SOFTWARE=1 LP_NUM_THREADS=2 PYTHONDONTWRITEBYTECODE=1
export AE_SINK=ALSA PULSE_SERVER=none
cd "$HOME"
test "$(id -u)" -ne 0
test "$(awk -F: 'NR>2 {gsub(/ /,"",$1); print $1}' /proc/net/dev)" = lo
test "$(wc -l < /proc/net/route)" -eq 1
test ! -e /var/run/docker.sock
test ! -e /dev/dri
test -f retry-fixture
mkdir -m 700 -p "$XDG_RUNTIME_DIR"
http='' x='' kodi=''
trap 'for pid in "$kodi" "$x" "$http"; do if [[ -n "$pid" ]]; then kill -TERM "$pid" 2>/dev/null || true; fi; done' EXIT
python3 -B /fixture/server.py guide-fill > fixture.log 2>&1 & http=$!
Xvfb :99 -screen 0 1280x720x24 -nolisten tcp -ac > xvfb.log 2>&1 & x=$!
for _ in {1..45}; do
    if xdpyinfo >/dev/null 2>&1; then break; fi
    sleep .2
done
xdpyinfo >/dev/null
for phase in before after; do
    dbus-run-session -- kodi --standalone > "kodi-$phase-std.log" 2>&1 & kodi=$!
    printf 'Started Kodi launcher PID %s (%s restart)\n' "$kodi" "$phase"
    python3 -B -u /fixture/guide_fill_retry.py "$phase"
    wait "$kodi"
    printf 'Kodi launcher PID %s exited (%s restart)\n' "$kodi" "$phase"
    kodi=''
    if [[ $phase == before ]]; then
        cp .kodi/temp/kodi.log kodi-before.log
        python3 -B /fixture/guide_fill_retry.py hide
    fi
done
