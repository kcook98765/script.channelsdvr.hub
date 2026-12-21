#!/usr/bin/env bash
# Exact installed-ZIP qualification in disposable stock Kodi profiles.
set -euo pipefail
umask 077

if [[ ${1:-} == --inside ]]; then
    [[ $# -eq 4 && $(id -u) -ne 0 && $HOME == /home/kodi ]]
    [[ $(awk -F: 'NR>2 {gsub(/ /,"",$1); print $1}' /proc/net/dev) == lo ]]
    [[ $(wc -l < /proc/net/route) -eq 1 && ! -e /var/run/docker.sock && ! -e /dev/dri ]]
    cd "$HOME"
    export DISPLAY=:99 XDG_RUNTIME_DIR="$HOME/runtime" LIBGL_ALWAYS_SOFTWARE=1 LP_NUM_THREADS=2
    export PULSE_SERVER=none PYTHONDONTWRITEBYTECODE=1 TZ=UTC
    mkdir -m 700 "$XDG_RUNTIME_DIR"
    x='' server='' kodi=''
    trap 'for pid in "$kodi" "$server" "$x"; do if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi; done' EXIT
    if [[ $2 == piers ]]; then
        mkdir -m 1777 /tmp/.X11-unix
        env LD_LIBRARY_PATH=/toolkit/usr/lib/x86_64-linux-gnu \
            /toolkit/usr/bin/Xvfb "$DISPLAY" -screen 0 1280x720x24 -nolisten tcp -noreset > xvfb.log 2>&1 &
    else
        Xvfb "$DISPLAY" -screen 0 1280x720x24 -nolisten tcp > xvfb.log 2>&1 &
    fi
    x=$!
    python3 -B /fixture/server.py serve "$4" > fixture-http.jsonl 2>&1 &
    server=$!
    for _ in {1..80}; do
        if xdpyinfo >/dev/null 2>&1 && grep -q 'fixture ready' fixture-http.jsonl; then break; fi
        kill -0 "$server" "$x"
        sleep .2
    done
    xdpyinfo >/dev/null
    grep -q 'fixture ready' fixture-http.jsonl
    if [[ $3 == cached ]]; then
        python3 -B /fixture/server.py seed "$4" > seed.log 2>&1
    fi
    if [[ $2 == piers ]]; then
        libraries=/app/lib:/opt/mesa/lib:/opt/fdo/lib/x86_64-linux-gnu:/opt/fdo/lib/x86_64-linux-gnu/pulseaudio:/opt/fdo/lib
        env KODI_DATA="$HOME/.kodi" KODI_HOME=/app/share/kodi KODI_BIN_HOME=/app/lib/kodi \
            PYTHONHOME=/opt/fdo PYTHONPATH=/app/lib/python3.14/site-packages:/opt/fdo/lib/python3.14/site-packages \
            GCONV_PATH=/opt/fdo/lib/x86_64-linux-gnu/gconv LIBGL_DRIVERS_PATH=/opt/mesa/lib/dri \
            __EGL_VENDOR_LIBRARY_FILENAMES=/opt/mesa/share/glvnd/egl_vendor.d/50_mesa.json \
            /opt/fdo/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 --library-path "$libraries" \
            /app/lib/kodi/kodi.bin --debug --windowing=x11 --fullscreen > console.log 2>&1 &
    else
        dbus-run-session -- kodi --standalone > console.log 2>&1 &
    fi
    kodi=$!
    python3 -B -u /fixture/server.py drive "$2" "$3" "$4" | tee gui.log
    wait "$kodi"
    exit
fi

[[ $# -eq 2 || ($# -eq 3 && $3 == --stage-only) ]]
[[ $(id -u) -ne 0 && $2 =~ ^[0-9a-f]{64}$ ]]
package=$(realpath "$1")
driver=$(realpath "$(dirname "$0")")
output=$(mktemp -d "${TMPDIR:-/tmp}/hub-051-native.XXXXXXXX")
runtime=/home/kyle/kodi-workspaces/kodi-scene-engine/.work/standalone
lanes=(piers omega matrix nexus)
modes=(cold cached)
socket=/var/run/docker.sock
if [[ -S /run/user/$(id -u)/docker.sock ]]; then socket=/run/user/$(id -u)/docker.sock; fi
docker=(docker --host "unix://$socket")
for lane in "${lanes[@]}"; do
    for mode in "${modes[@]}"; do
        run="$output/$lane-$mode"
        python3 -B "$driver/qualify_051_native.py" stage "$run" "$package" "$2" "$lane" "$mode"
        cp -- "$driver/run_051_native.sh" "$run/fixture/run.sh"
    done
done
printf 'Fresh exact-ZIP profiles staged in %s\n' "$output"
if [[ ${3:-} == --stage-only ]]; then exit; fi
printf 'lane\tmode\tresult\n' > "$output/results.tsv"
result=0
for lane in "${lanes[@]}"; do
    case "$lane" in
        matrix) image=sha256:20b99e482dbc321f6f3a1ae5f5723c7380a4094f0f44d5e8e9af8aa621805223 ;;
        nexus) image=sha256:7d672a38b4bbfcbcbd0fe2e60968e894436ee20ecb1c0bd6443e2850d8afd6e3 ;;
        omega) image=sha256:cc7dabe7d25a1559f254d55adc420afd874713d44ae06311e041a4c07d5792f1 ;;
        piers)
            printf '%s  %s\n' b0c0287f2dc9bc483c2029f6c5676d251f7958d15b4157ffd347ada2aea45f7a \
                "$runtime/checkout/app-current/files/lib/kodi/kodi.bin" | sha256sum --strict --status -c -
            ;;
    esac
    for mode in "${modes[@]}"; do
        run="$output/$lane-$mode"
        now=$(date +%s)
        if (( now % 1800 < 110 || now % 1800 > 1550 )); then
            printf '%s\t%s\tpending UTC fixture window\n' "$lane" "$mode" >> "$output/results.tsv"
            result=1
            continue
        fi
        opening=$((now-now%1800))
        if [[ $lane == piers ]]; then
            launch=(bwrap --unshare-all --die-with-parent --clearenv
                --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 --ro-bind /bin /bin
                --ro-bind /etc/fonts /etc/fonts --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group
                --dev /dev --proc /proc --tmpfs /tmp
                --ro-bind "$runtime/tools" /toolkit --ro-bind "$runtime/checkout/app-current/files" /app
                --ro-bind "$runtime/checkout/platform/files" /opt/fdo --ro-bind "$runtime/checkout/gl/files" /opt/mesa
                --ro-bind "$run/fixture" /fixture --bind "$run/home" /home/kodi
                --setenv PATH /usr/bin:/bin --setenv HOME /home/kodi --setenv LANG C.UTF-8)
        else
            if [[ $("${docker[@]}" image inspect --format '{{.Id}}' "$image" 2>"$run/daemon.log") != "$image" ]]; then
                printf '%s\t%s\tpending pinned local image unavailable\n' "$lane" "$mode" >> "$output/results.tsv"
                result=1
                continue
            fi
            launch=("${docker[@]}" run --rm --init --pull=never --network none --read-only
                --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges
                --memory 3g --cpus 3 --pids-limit 256 --shm-size 256m --tmpfs /tmp:rw,exec,mode=1777
                --mount "type=bind,source=$run/fixture,target=/fixture,readonly"
                --mount "type=bind,source=$run/home,target=/home/kodi"
                --env HOME=/home/kodi --entrypoint /bin/bash "$image")
        fi
        inner=(/fixture/run.sh --inside "$lane" "$mode" "$opening")
        if [[ $lane == piers ]]; then inner=(/bin/bash "${inner[@]}"); fi
        if timeout --kill-after=8s 220s "${launch[@]}" "${inner[@]}" > "$run/run.log" 2>&1 &&
                [[ -s $run/home/receipt.json ]]; then
            printf '%s\t%s\tpassed\n' "$lane" "$mode" >> "$output/results.tsv"
        else
            printf '%s\t%s\tfailed or sandbox-blocked\n' "$lane" "$mode" >> "$output/results.tsv"
            result=1
        fi
    done
done
cat "$output/results.tsv"
exit "$result"
