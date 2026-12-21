"""Stage and drive the exact 0.5.1 ZIP in the disposable stock Kodi harness."""

import json
from hashlib import sha256
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
from time import time
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ADDON = 'script.channelsdvr.hub'
ORIGIN = 'http://127.0.0.1:8089'
HOME = Path('/home/kodi')
FIXTURE = Path('/fixture')
VERSION = '2026.10.24.0621'
SLOT = 1800
SEED = Path('/home/kyle/msa2-work/hub-0411-qualification.DjhRE55a/implementation/'
            '.local/guide-scalability/native-reviewed/piers-forum33/fixture/ui.py')
SEED_SHA = '6ef969292cb8e998bb692a534a50c3c7f27b4a2c69554332f61d86d4738acca5'


def settings(path, values):
    root = ET.Element('settings', version='2')
    for key, value in values.items():
        ET.SubElement(root, 'setting', id=key).text = value
    ET.ElementTree(root).write(path, encoding='utf-8')


def stage(path, package, digest, lane, mode):
    assert sha256(package.read_bytes()).hexdigest() == digest
    assert sha256(SEED.read_bytes()).hexdigest() == SEED_SHA
    home, fixture = path / 'home', path / 'fixture'
    addons = home / '.kodi/addons'
    profile = home / '.kodi/userdata/addon_data' / ADDON
    profile.mkdir(parents=True)
    addons.mkdir()
    fixture.mkdir()
    shutil.copyfile(SEED, fixture / 'ui.py')
    shutil.copyfile(__file__, fixture / 'server.py')
    shutil.copyfile(package, fixture / 'candidate.zip')
    with ZipFile(package) as archive:
        files = archive.infolist()
        assert files and archive.testzip() is None
        assert len({item.filename for item in files}) == len(files)
        for item in files:
            name = PurePosixPath(item.filename)
            assert name.parts[0] == ADDON and len(name.parts) > 1 and '..' not in name.parts
            assert not item.is_dir() and stat.S_ISREG(item.external_attr >> 16)
            destination = addons.joinpath(*name.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(item))
    addon = ET.parse(addons / ADDON / 'addon.xml').getroot()
    assert (addon.get('id'), addon.get('version')) == (ADDON, '0.5.1')
    settings(home / '.kodi/userdata/guisettings.xml', {
        'general.addonupdates': '2', 'lookandfeel.skin': 'skin.estuary',
        'lookandfeel.enablerssfeeds': 'false', 'locale.language': 'resource.language.en_gb',
        'services.webserver': 'false', 'services.esenabled': 'true',
        'services.esallinterfaces': 'false', 'services.zeroconf': 'false',
        'network.usehttpproxy': 'false', 'audiooutput.passthrough': 'false',
        'addons.unknownsources': 'false',
    })
    settings(profile / 'settings.xml', {
        'server_origin': ORIGIN, 'development_metadata_enabled': 'true',
        'dvr_allow_record_create': 'true', 'dvr_allow_pass_create': 'true',
        'guide_refresh_hours': '0', 'show_sync_progress': 'false',
    })
    (home / 'fixture-origin').write_text(ORIGIN)
    (fixture / 'plan.json').write_text(json.dumps(dict(lane=lane, mode=mode, sha256=digest))+'\n')


def channel(source, key, number, hidden=False):
    return dict(source_id=source, id=key, number=number, name='Fixture '+number,
                station_id='fixture-station', hidden=hidden)


CHANNELS = (
    channel('fixed-a', 'a', '1'), channel('fixed-b', 'b', '1'),
    channel('fixed-a', 'empty', '2'), channel('fixed-a', 'unseen', '88'),
    channel('fixed-a', 'hidden', '99', True),
)


def guide_rows(start, opening):
    index = (start-opening)//SLOT
    source = CHANNELS[index % 2]
    anchor = start-index % 2*SLOT
    rows = [(source, [dict(ProgramID='fixture-'+str(anchor), Title='Fixture airing '+('B' if index % 2 else 'A'),
                           Time=anchor, Duration=2*SLOT)])]
    rows.extend((row, []) for row in (CHANNELS[2], CHANNELS[4]))
    return [dict(Channel=dict(DeviceID=row['source_id'], ChannelID=row['id'], Station=row['station_id']),
                 Airings=airings) for row, airings in rows]


def serve(opening):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    routes = {'/status': {'version': VERSION}, '/api/v1/channels': CHANNELS,
              '/api/v1/jobs': [], '/api/v1/episodes': [], '/dvr/jobs': [], '/dvr/rules': [],
              '/dvr/files': {'items': [], 'total': 0}, '/dvr': {},
              '/dvr/activity': {'streams': [], 'recordings': [], 'workers': [], 'other': []}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            request = urlsplit(self.path)
            print(json.dumps(dict(method='GET', target=self.path)), flush=True)
            payload = routes.get(request.path)
            if request.path == '/devices/ANY/guide':
                query = parse_qs(request.query)
                if (set(query) == {'time', 'duration', 'raw'} and query['duration'] == ['1800']
                        and query['raw'] == ['false'] and len(query['time']) == 1 and query['time'][0].isdigit()):
                    payload = guide_rows(int(query['time'][0]), opening)
            body = json.dumps(payload).encode()
            self.send_response(200 if payload is not None else 404)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def deny(self):
            print(json.dumps(dict(method=self.command, target=self.path)), flush=True)
            self.send_error(405)

        do_POST = do_PUT = do_PATCH = do_DELETE = deny

    assert Path.home() == HOME
    with ThreadingHTTPServer(('127.0.0.1', 8089), Handler) as server:
        print('fixture ready', flush=True)
        server.serve_forever()


def seed(opening):
    sys.path.insert(0, str(HOME / '.kodi/addons' / ADDON / 'resources/lib'))
    from channels_dvr.guide_disk_cache import GuideDiskCache
    from channels_dvr.guide_slot_fill import fill_next
    from channels_dvr.live_loader import DevelopmentConfig
    from channels_dvr.metadata_http import ChannelsMetadataClient
    from channels_dvr.metadata_models import public_channels

    profile = HOME / '.kodi/userdata/addon_data' / ADDON
    cfg = DevelopmentConfig(ORIGIN, expected_version=VERSION)
    keys = frozenset(c.key for c in public_channels(CHANNELS, cfg.namespace).items)
    cache = GuideDiskCache(str(profile), 2, storage_mode='128')
    for offset in range(10):
        client = ChannelsMetadataClient(ORIGIN, namespace=cfg.namespace, expected_version=VERSION)
        start, _, _ = fill_next(cache, cfg, (VERSION, keys), client, opening+offset*10, 0,
                                'standard', 'native-fixture', lambda: None)
        assert start == opening+offset*SLOT


def maintenance(ui):
    for _ in range(5):
        if ui.focused(201):
            break
        ui.key('Back')
    ui.expect_focus(201)
    ui.seek('Right', lambda: ui.focused(205), 'Settings tab', steps=6)
    ui.key('Select')
    ui.wait(lambda: ui.label(110) == 'Channels DVR Hub | Settings', 'Settings')
    if not ui.focused(100):
        ui.key('Down')
    ui.expect_focus(100)
    ui.key('Down')
    ui.key('Select')
    ui.wait(lambda: ui.label(112) == 'Maintenance', 'Maintenance tiles')
    if not ui.focused(100):
        ui.key('Down')
    ui.expect_focus(100)
    ui.key('Down')
    ui.key('Down')
    ui.key('Right')
    owner = ui.window()
    ui.key('Select')
    ui.wait(lambda: ui.window() != owner and 'Clear Guide Cache' in (ui.label(1), ui.label(200)),
            'Clear Guide Cache confirmation')
    assert ui.focused_label() == 'No'
    ui.key('Right')
    ui.wait(lambda: ui.focused_label() == 'Yes', 'explicit confirmation for disposable cache')
    ui.key('Select')
    ui.wait(lambda: ui.window() == owner and ui.label(112) == 'Maintenance', 'return to Maintenance')
    profile = HOME / '.kodi/userdata/addon_data' / ADDON
    ui.wait(lambda: not (profile / 'guide-preview-v1.sqlite3').exists(), 'disposable Guide cache cleared')


def drive(lane, mode, opening):
    import ui

    plan = json.loads((FIXTURE / 'plan.json').read_text())
    assert (lane, mode) == (plan['lane'], plan['mode'])
    package = FIXTURE / 'candidate.zip'
    assert sha256(package.read_bytes()).hexdigest() == plan['sha256']
    assert ET.parse(HOME / '.kodi/userdata/guisettings.xml').findtext(
        ".//setting[@id='addons.unknownsources']") == 'false'
    ui.fixture(lane)
    details = ui.rpc('Addons.GetAddonDetails', addonid=ADDON, properties=['version', 'enabled'])['addon']
    assert details['version'] == '0.5.1' and details['enabled']
    with ZipFile(package) as archive:
        assert all((HOME / '.kodi/addons' / name).read_bytes() == archive.read(name) for name in archive.namelist())
    ui.launch('Guide')
    ui.wait(lambda: ui.label(150) == 'Fixture airing A', 'first exact-source listing')
    assert ui.label(120).startswith('1 ') and ui.label(121).startswith('2 ')
    assert not any(ui.flag(f'Control.IsVisible({120+i})') for i in range(2, 6))
    ui.key('Right')
    ui.wait(lambda: ui.label(150) == 'Fixture airing B', 'adjacent reply uses the alternate exact source')
    ui.key('Select')
    assert not ui.flag('Control.IsVisible(302)'), 'ambiguous number offered Record'
    ui.key('Back')
    ui.expect_focus(100)
    if mode == 'cached':
        for _ in range(4):
            ui.key('Right')
        ui.wait(lambda: 'Cached listings' in ui.label(153), 'browse the installed ZIP using saved slots', 35)
        assert not any(ui.flag(f'Control.IsVisible({120+i})') for i in range(2, 6))
    ui.key('Select')
    ui.seek('Right', lambda: ui.focused(304), 'Guide More')
    ui.key('Select')
    ui.wait(lambda: ui.window() == 12000, 'Guide More menu')
    ui.choose('Search programmes')
    ui.expect_focus(306)
    ui.key('Select')
    ui.wait(lambda: ui.window() in (12000, 10103), 'Search input')
    if ui.window() == 12000:
        ui.choose('Enter search', partial=True)
    ui.wait(lambda: ui.window() == 10103, 'Search keyboard')
    ui.rpc('Input.SendText', text='Fixture airing', done=True)
    ui.expect_focus(100)
    if mode == 'cached':
        maintenance(ui)
    assert not ui.rpc('Player.GetActivePlayers')
    requests = [json.loads(line) for line in (HOME / 'fixture-http.jsonl').read_text().splitlines()
                if line.startswith('{')]
    assert requests and all(row['method'] == 'GET' for row in requests)
    guides = [row['target'] for row in requests if '/guide?' in row['target']]
    assert 1 <= len(guides) <= (38 if mode == 'cached' else 28), guides
    assert all(urlsplit(path).path == '/devices/ANY/guide' and
               parse_qs(urlsplit(path).query)['duration'] == ['1800'] for path in guides)
    assert not any('/channels.m3u' in row['target'] for row in requests)
    assert opening <= time() < opening+SLOT, 'native fixture crossed a UTC half-hour'
    result = dict(lane=lane, mode=mode, sha256=plan['sha256'], guide_requests=len(guides), all_requests=len(requests),
                  maintenance_confirmed=mode == 'cached')
    (HOME / 'receipt.json').write_text(json.dumps(result, indent=2)+'\n')
    ui.rpc('Application.Quit')


if __name__ == '__main__':
    command, *args = sys.argv[1:]
    if command == 'stage':
        stage(Path(args[0]), Path(args[1]), *args[2:])
    elif command == 'serve':
        serve(int(args[0]))
    elif command == 'seed':
        seed(int(args[0]))
    elif command == 'drive':
        drive(args[0], args[1], int(args[2]))
    else:
        raise SystemExit('Unknown fixture step')
