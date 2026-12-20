#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -lt 1 || $# -gt 2 || ${2-} != "" && ${2-} != --dry-run ]]; then
    echo "Usage: bash $0 RELEASE_049_NATIVE_GUIDE_HARNESS [--dry-run]" >&2
    exit 2
fi
source=$(cd "$(dirname "$0")/.." && pwd)
harness=$(realpath "$1")
image=sha256:cc7dabe7d25a1559f254d55adc420afd874713d44ae06311e041a4c07d5792f1
results="$source/.local/guide-fill"
mkdir -p "$results"
run=$(mktemp -d "$results/native-omega.XXXXXXXX")
printf 'Receipts in %s\n' "$run"
mkdir "$run/fixture" "$run/media"
for file in boot.sh ui.py prepare.py; do
    cp "$harness/$file" "$run/fixture/$file"
done
cp "$source/tools/test_kodi_guide_fill.py" "$run/fixture/server.py"
cp "$source/tools/test_kodi_guide_fill.py" "$run/fixture/guide_fill.py"
cp "$source/tests/guide_fill_fixture.py" "$source/tests/guide_parity_fixture.py" "$run/fixture/"
python3 -B - "$source" "$run" <<'PY'
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

source, run = map(Path, sys.argv[1:])
sys.path.insert(0, str(run / 'fixture'))
from prepare import ADDON, prepare

prepare(source, run / 'home', 'omega', 'guide-parity')
path = run / 'home/.kodi/userdata/addon_data' / ADDON / 'settings.xml'
tree = ET.parse(path)
ET.SubElement(tree.getroot(), 'setting', id='guide_refresh_hours').text = '0'
tree.write(path, encoding='utf-8')
PY
ffmpeg -hide_banner -loglevel error -nostdin \
    -f lavfi -i 'testsrc2=size=320x180:rate=25' -f lavfi -i 'sine=frequency=440:sample_rate=48000' \
    -t 20 -c:v libx264 -threads 1 -preset ultrafast -pix_fmt yuv420p -c:a aac -f mpegts "$run/media/watch.ts"
if [[ ${2-} == --dry-run ]]; then
    echo 'Staged the add-on, loopback fixture, generated media and a fresh profile.'
    exit 0
fi

docker image inspect --format '{{.Id}}' "$image" > "$run/image.id" 2> "$run/preflight.log" || {
    cat "$run/preflight.log" >&2
    exit 1
}
test "$(cat "$run/image.id")" = "$image"
fixture_owner=$(stat -c '%u:%g' "$source")
test "${fixture_owner%%:*}" != 0
if [[ $(id -u) == 0 ]]; then
    chown -R "$fixture_owner" "$run"
fi
docker run --rm --init --pull=never --network none --read-only \
    --user "$fixture_owner" --cap-drop ALL --security-opt no-new-privileges \
    --memory 3g --cpus 3 --pids-limit 256 --shm-size 256m --tmpfs /tmp:rw,exec,mode=1777 \
    --mount "type=bind,source=$run/home,target=/home/kodi" \
    --mount "type=bind,source=$run/media,target=/media-fixture,readonly" \
    --mount "type=bind,source=$run/fixture,target=/fixture,readonly" \
    --entrypoint /usr/bin/timeout "$image" --kill-after=8s 180s \
    /bin/bash /fixture/boot.sh omega guide-fill guide_fill 2>&1 | tee "$run/result.log"
