#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -lt 1 || $# -gt 3 ]]; then
    echo "Usage: bash $0 RELEASE_049_NATIVE_GUIDE_HARNESS [--repair|--retry|--watch-busy] [--dry-run]" >&2
    exit 2
fi
source=$(cd "$(dirname "$0")/.." && pwd)
harness=$(realpath "$1")
shift
mode=watch
dry_run=false
for option in "$@"; do
    case $option in
        --repair|--retry|--watch-busy)
            test "$mode" = watch
            mode=${option#--}
            ;;
        --dry-run) dry_run=true ;;
        *) exit 2 ;;
    esac
done
image=sha256:cc7dabe7d25a1559f254d55adc420afd874713d44ae06311e041a4c07d5792f1
results="$source/.local/guide-fill"
mkdir -p "$results"
run=$(mktemp -d "$results/native-omega.XXXXXXXX")
printf 'Receipts in %s\n' "$run"
mkdir "$run/fixture" "$run/media"
for file in boot.sh ui.py prepare.py; do
    cp "$harness/$file" "$run/fixture/$file"
done
(
    cd "$run/fixture"
    sha256sum --status -c <<'SUMS'
ab5744193aea5829be07999d63ba42d10b27775a6188d2d5c8558e133fc565f6  boot.sh
581ca34fafd4265773c059598fb68cd9010ffcc6002baf2806e6c1f68c9965a2  prepare.py
6ef969292cb8e998bb692a534a50c3c7f27b4a2c69554332f61d86d4738acca5  ui.py
SUMS
) || { echo 'Unexpected stock Kodi harness files.' >&2; exit 1; }
cp "$source/tools/test_kodi_guide_fill.py" "$run/fixture/server.py"
cp "$source/tools/test_kodi_guide_fill.py" "$run/fixture/guide_fill.py"
cp "$source/tools/guide_fill_rpc.py" "$run/fixture/"
cp "$source/tests/guide_fill_fixture.py" "$source/tests/guide_parity_fixture.py" "$run/fixture/"
boot=boot.sh
limit=180s
if [[ $mode == retry ]]; then
    boot=retry_boot.sh
    limit=330s
    cp "$source/tools/kodi_guide_fill_retry_boot.sh" "$run/fixture/$boot"
    cp "$source/tools/test_kodi_guide_fill_retry.py" "$run/fixture/guide_fill_retry.py"
fi
python3 -B - "$source" "$run" "$mode" <<'PY'
from io import BytesIO
from hashlib import sha256
import os
from pathlib import Path
import runpy
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

source, run = map(Path, sys.argv[1:3])
mode = sys.argv[3]
sys.path.insert(0, str(run / 'fixture'))
from prepare import ADDON, prepare

if os.geteuid() == 0:
    os.environ.update(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='safe.directory', GIT_CONFIG_VALUE_0=str(source))
packager = runpy.run_path(str(source / 'tools/package.py'))
_, files, commit = packager['read_runtime']()
git = packager['git']
baseline = 'd4f07bb6e946ada47cbfcc5f5b00b6df77ca0da6'
assert git('rev-parse', f'{commit}:{ADDON}') == git('rev-parse', f'{baseline}:{ADDON}'), 'Unexpected runtime tree'
payload = packager['archive'](files)
install = run / 'extracted-package'
with ZipFile(BytesIO(payload)) as package:
    assert package.testzip() is None
    package.extractall(install)
(run / 'runtime-package.zip').write_bytes(payload)
(run / 'runtime.txt').write_text(f'checkout={commit}\nruntime={baseline}\n'
                                 f'archive_sha256={sha256(payload).hexdigest()}\nmode={mode}\n')

home = run / 'home'
prepare(install, home, 'omega', 'guide-parity')
path = home / '.kodi/userdata/addon_data' / ADDON / 'settings.xml'
tree = ET.parse(path)
ET.SubElement(tree.getroot(), 'setting', id='guide_refresh_hours').text = '0'
if mode in ('repair', 'retry'):
    ET.SubElement(tree.getroot(), 'setting', id='guide_cache_days').text = '2'
    ET.SubElement(tree.getroot(), 'setting', id='show_sync_progress').text = 'true'
    (home / f'{mode}-fixture').touch()
if mode == 'retry':
    from guide_fill_retry import shorten_disposable_sweep
    shorten_disposable_sweep(home / '.kodi/addons' / ADDON)
if mode == 'watch-busy':
    (home / 'watch-busy-fixture').touch()
tree.write(path, encoding='utf-8')
PY
if [[ $mode == watch || $mode == watch-busy ]]; then
    if [[ -n ${KODI_GUIDE_WATCH_MEDIA:-} ]]; then
        cp -- "$KODI_GUIDE_WATCH_MEDIA" "$run/media/watch.ts"
        (
            cd "$run/media"
            sha256sum --status -c <<'SUMS'
17b2c015f725d1df7da0cf4e9b165690b1fabfb9aad59144b4792834b6d13c7e  watch.ts
SUMS
        ) || { echo 'Unexpected prebuilt Watch fixture media.' >&2; exit 1; }
    else
        ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'testsrc2=size=320x180:rate=25' -f lavfi -i 'sine=frequency=440:sample_rate=48000' \
        -t 20 -c:v libx264 -threads 1 -preset ultrafast -pix_fmt yuv420p -c:a aac -f mpegts "$run/media/watch.ts"
    fi
fi
if [[ $dry_run == true ]]; then
    echo 'Staged the add-on and loopback fixture in a fresh profile.'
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
    --entrypoint /usr/bin/timeout "$image" --kill-after=8s "$limit" \
    /bin/bash "/fixture/$boot" omega guide-fill guide_fill 2>&1 | tee "$run/result.log"
