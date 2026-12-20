"""Loopback-only Guide fill replay for the disposable Kodi fixture."""

import json
from pathlib import Path
import re
import sys
from time import sleep, time, time_ns
from urllib.parse import parse_qs, urlsplit

from guide_fill_fixture import SLOT, SOURCE, VERSION, catalog, guide_rows

ALT_SOURCE = 'HDHR-fixture-alt'
ORIGIN = 'http://127.0.0.1:8089'
EXPORT = f'/devices/{ALT_SOURCE}/channels.m3u?format=ts&codec=copy'
MEDIA = f'/devices/{ALT_SOURCE}/channels/alt-2/stream.mpg'


def native_catalog():
    rows = catalog()
    rows[1]['source_name'] = 'Fixture primary'
    rows.append(dict(source_id=ALT_SOURCE, id='alt-2', number='2', name='Fixture alternate',
                     source_name='Fixture alternate source'))
    return rows


def fixture_route(target, opening, incomplete):
    url = urlsplit(target)
    if url.path == '/devices/ANY/guide':
        query = parse_qs(url.query)
        try:
            start, = query['time']
            duration, = query['duration']
            start, duration = int(start), int(duration)
        except (KeyError, ValueError):
            return 400, None
        if query.get('raw') != ['false'] or start < 0 or duration not in (SLOT, 12 * SLOT):
            return 400, None
        return 200, guide_rows(start, duration, opening, incomplete=incomplete)
    routes = {'/status': {'version': VERSION}, '/api/v1/channels': native_catalog,
              '/devices': [{'DeviceID': SOURCE, 'Channels': [{'ID': '2', 'GuideNumber': '2'}]},
                           {'DeviceID': ALT_SOURCE, 'Channels': [{'ID': 'alt-2', 'GuideNumber': '2'}]}],
              '/api/v1/jobs': [], '/api/v1/episodes': [], '/dvr/jobs': [], '/dvr/rules': [],
              '/dvr/files': {'items': [], 'total': 0}, '/dvr': {},
              '/dvr/activity': {'streams': [], 'recordings': [], 'workers': [], 'other': []}}
    if url.path not in routes:
        return 404, None
    value = routes[url.path]
    return 200, value() if callable(value) else value


def repair_route(target, opening, idle):
    section = urlsplit(target)
    if section.path == '/api/v1/channels':
        return 200, [dict(source_id=SOURCE, id=str(number), number=str(number),
                          name=f'Fixture channel {number}', station_id=f'fixture-{number}') for number in (1, 2)]
    if section.path != '/devices/ANY/guide':
        return fixture_route(target, opening, True)
    query = parse_qs(section.query)
    try:
        start = int(query['time'][0])
        duration = int(query['duration'][0])
    except (KeyError, IndexError, ValueError):
        return 400, None
    if duration != SLOT or query.get('raw') != ['false']:
        return 400, None
    offset = (start-opening)//SLOT
    rows = guide_rows(start, duration, opening, incomplete=False)
    if offset == 0:
        return 200, [*rows, None]
    if idle and offset == 1:
        return 503, None
    if offset == 2:
        return 200, []
    if offset == 3:
        return 200, [dict(row, Airings=[]) for row in rows]
    return 200, rows


def media_range(header, size):
    """Return inclusive bounds for a single byte range, or None for 416."""
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', header)
    if not match or not size:
        return None
    first, last = match.groups()
    if not first:
        length = int(last or 0)
        return (max(0, size - length), size - 1) if length else None
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end else None


def serve():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Lock

    home = Path.home()
    retry = (home / 'retry-fixture').exists()
    if retry:
        from guide_fill_retry import retry_route
    if home != Path('/home/kodi') or (home / 'fixture-origin').read_text() != ORIGIN:
        raise RuntimeError('Use the disposable loopback fixture profile.')

    watch_busy = (home / 'watch-busy-fixture').exists()
    hold_guard = Lock()
    hold_done = Event()
    hold_begin = home / 'watch-fill-begin'
    hold_end = home / 'watch-fill-end'

    def hold_background_window(target, status):
        if (not watch_busy or status != 200 or not (home / 'arm-watch-fill').exists()
                or urlsplit(target).path != '/devices/ANY/guide'):
            return
        with hold_guard:
            if hold_begin.exists():
                return
            hold_begin.touch()
        hold_done.wait(4.5)
        hold_end.touch()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == EXPORT:
                hold_done.set()
                playlist = f'#EXTM3U\n#EXTINF:-1 channel-id="alt-2" tvg-chno="2",Fixture\n{ORIGIN}{MEDIA}\n'
                self.send_body(200, 'audio/x-mpegurl', playlist.encode())
                return
            if self.path == MEDIA:
                body = Path('/media-fixture/watch.ts').read_bytes()
                size = len(body)
                requested = self.headers.get('Range') if self.command == 'GET' else None
                bounds = (0, size - 1) if requested is None else media_range(requested, size)
                status = 200 if requested is None else (206 if bounds else 416)
                chunk = body[bounds[0]:bounds[1]+1] if bounds else b''
                self.send_response(status)
                self.send_header('Content-Type', 'video/mp2t')
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Length', str(len(chunk)))
                if status == 206:
                    self.send_header('Content-Range', f'bytes {bounds[0]}-{bounds[1]}/{size}')
                elif status == 416:
                    self.send_header('Content-Range', f'bytes */{size}')
                self.end_headers()
                if self.command == 'GET':
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                return
            # Anchor to the current half-hour. The driver rejects a replay
            # started too close to rollover.
            initial = int(time()) // SLOT * SLOT
            if retry:
                status, value = retry_route(self.path, initial, repair_route)
            elif (home / 'repair-fixture').exists():
                status, value = repair_route(self.path, initial, (home / 'allow-idle-fault').exists())
            else:
                status, value = fixture_route(self.path, initial, not (home / 'positive').exists())
            hold_background_window(self.path, status)
            self.send_body(status, 'application/json', json.dumps(value).encode())

        def do_HEAD(self):
            if self.path == MEDIA:
                self.do_GET()
            else:
                self.send_error(404)

        def send_body(self, status, content_type, body):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def reject_write(self):
            self.send_error(405)

        do_POST = do_PUT = do_PATCH = do_DELETE = reject_write

    ThreadingHTTPServer(('127.0.0.1', 8089), Handler).serve_forever()


def drive(lane):
    from ui import expect_focus, fixture, flag, focused_label, key, label, launch, rpc, wait, window

    if Path('/home/kodi/repair-fixture').exists():
        return drive_repair(lane)

    def open_pane(hub):
        for _ in range(4):
            sleep(.5)
            if flag('Control.IsVisible(304)'):
                return
            if window() == hub and flag('Control.HasFocus(100)'):
                key('Select')
        wait(lambda: flag('Control.IsVisible(304)'), 'Guide pane actually open')

    home = Path('/home/kodi')
    busy = (home / 'watch-busy-fixture').exists()
    fixture(lane)
    assert SLOT - int(time()) % SLOT > 100, 'Run away from the half-hour boundary'
    launch('Guide')
    hub = window()
    wait(lambda: label(114) == 'Incomplete Guide preview', 'Cold preview notice')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 0', 'First listing')
    expect_focus(100)
    key('Down')
    wait(lambda: label(150) == 'Fixture listing 2 at slot 0', 'Second channel')
    key('Right')
    wait(lambda: label(150) == 'Fixture listing 2 at slot 1', 'Later half-hour')
    open_pane(hub)
    assert window() == hub
    expect_focus(301)
    assert not flag('Control.IsVisible(302)')
    log = Path('fixture.log').read_text()
    starts = re.findall(r'GET /devices/ANY/guide\?time=(\d+)&duration=1800&raw=false HTTP', log)
    assert len(starts) == 4 and all(int(b) - int(a) == SLOT for a, b in zip(starts, starts[1:]))
    assert not re.search('channels\\.m3u|stream\\.mpg', log)
    print('Cold preview reached four exact windows and exposed only the Watch action.', flush=True)

    key('Select')
    wait(lambda: window() != hub and focused_label() == 'Cancel', 'Source choice defaults to Cancel')
    key('Select')
    expect_focus(301)
    assert not rpc('Player.GetActivePlayers')
    assert 'channels.m3u' not in Path('fixture.log').read_text()
    if busy:
        (home / 'arm-watch-fill').touch()
        key('Back')
        expect_focus(100)
        assert label(150) == 'Fixture listing 2 at slot 1'
        wait(lambda: (home / 'watch-fill-begin').is_file(), 'Idle half-hour request reached the server', 30)
        assert fill_claim_active(home), 'Held Guide read did not have an active saved-fill claim'
        open_pane(hub)
        expect_focus(301)
        assert not flag('Control.IsVisible(302)')
    key('Select')
    wait(lambda: window() != hub and focused_label() == 'Cancel', 'New explicit source choice')
    key('Down')
    key('Down')
    wait(lambda: 'Fixture alternate source' in focused_label(), 'Alternate exact source selected')
    confirmed = time_ns()
    key('Select')
    player = wait(lambda: video_player(rpc), 'Native video from the alternate source')
    rpc('Player.Stop', playerid=player)
    wait(lambda: not rpc('Player.GetActivePlayers'), 'Fixture player stopped')
    trace = Path('fixture.log').read_text()[len(log):]
    exports = re.findall(r'GET (\S+/channels\.m3u(?:\?\S*)?) HTTP', trace)
    streams = re.findall(r'GET (\S+/stream\.mpg(?:\?\S*)?) HTTP', trace)
    assert exports == [EXPORT, EXPORT] and streams and set(streams) == {MEDIA}
    print('Kodi decoded the explicitly selected source after two exact export reads.', flush=True)
    if busy:
        wait(lambda: (home / 'watch-fill-end').is_file(), 'Held Guide request released')
        begin = (home / 'watch-fill-begin').stat().st_mtime_ns
        end = (home / 'watch-fill-end').stat().st_mtime_ns
        assert begin <= confirmed < end, (begin, confirmed, end)
        (home / 'watch-overlap.json').write_text(json.dumps(
            dict(fill_start_ns=begin, watch_confirmation_ns=confirmed, fill_release_ns=end), indent=2) + '\n')
        print('The selected source was confirmed while the saved Guide response was held.', flush=True)

    for _ in range(5):
        if window() == 10000:
            break
        key('Back')
    Path('/home/kodi/positive').touch()
    launch('Guide')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 0' and
         not any(word in label(114) for word in ('Incomplete', 'Preparing', 'Updating', 'Loading')),
         'Canonical Guide')
    expect_focus(100)
    key('Right')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 1', 'Next listing')
    sleep(.5)
    key('Right')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 2', 'Future listing with 30 minutes lead')
    open_pane(window())
    wait(lambda: flag('Control.IsVisible(301)') and flag('Control.IsVisible(302)'),
         'Watch and Record controls')
    assert not rpc('Player.GetActivePlayers')
    assert not re.search(r'"(?:POST|PUT|PATCH|DELETE) |/hls', Path('fixture.log').read_text())
    print('Complete replay restored the positive actions without invoking them.', flush=True)


def fill_claim_active(home):
    from contextlib import closing
    import sqlite3

    store = home / '.kodi/userdata/addon_data/script.channelsdvr.hub/guide-preview-v1.sqlite3'
    with closing(sqlite3.connect(store.as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
        return db.execute("SELECT count(*) FROM guide_fill_runs WHERE token<>''").fetchone() == (1,)


def video_player(rpc):
    for player in rpc('Player.GetActivePlayers'):
        if player['type'] == 'video':
            ident = player['playerid']
            item = rpc('Player.GetItem', playerid=ident, properties=['file'])['item']
            position = rpc('Player.GetProperties', playerid=ident, properties=['time'])['time']
            if item.get('file') == ORIGIN + MEDIA and (position['seconds'] or position['milliseconds'] > 300):
                return ident


def drive_repair(lane):
    from contextlib import closing
    import sqlite3
    from ui import fixture, label, launch, rpc, wait

    fixture(lane)
    now = int(time())
    assert SLOT-now%SLOT > 120, 'Run away from the half-hour boundary'
    launch('Guide')
    wait(lambda: label(114).startswith('Incomplete Guide preview'), 'Cold preview remains visible')
    home = Path('/home/kodi')
    (home / 'allow-idle-fault').touch()
    wait(lambda: '2/96 checked' in label(114), 'Progress visible between idle Guide reads', 45)
    wait(lambda: '4/96 checked' in label(114), 'A later slot is still attempted after transport failure', 50)
    store = home / '.kodi/userdata/addon_data/script.channelsdvr.hub/guide-preview-v1.sqlite3'
    with closing(sqlite3.connect(store.as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('SELECT start,outcome FROM guide_fill_attempts ORDER BY start LIMIT 4').fetchall()
    first = now-now%SLOT
    assert rows == [(first, 'partial'), (first+SLOT, 'transport'),
                    (first+2*SLOT, 'known_empty'), (first+3*SLOT, 'row_gap')]
    assert not rpc('Player.GetActivePlayers')
    print('Packaged Hub checked four independent slots and kept progress visible after a failed read.', flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['guide-fill']:
        serve()
    elif len(sys.argv) == 3 and sys.argv[2] == 'guide-fill':
        drive(sys.argv[1])
    else:
        raise SystemExit('Use the isolated native Guide fill fixture.')
