"""Loopback-only Guide fill replay for the disposable Kodi fixture."""

import json
from pathlib import Path
import re
import sys
from time import monotonic, sleep, time, time_ns
from urllib.parse import parse_qs, urlsplit

from guide_fill_fixture import SLOT, SOURCE, VERSION, catalog, guide_rows

ALT_SOURCE = 'HDHR-fixture-alt'
ORIGIN = 'http://127.0.0.1:8089'
EXPORT = f'/devices/{ALT_SOURCE}/channels.m3u?format=ts&codec=copy'
MEDIA = f'/devices/{ALT_SOURCE}/channels/alt-2/stream.mpg'
GUIDE_PATH = '/devices/ANY/guide'
JOBS_PATH = '/api/v1/jobs'
FRESH_SUFFIX = ' (fresh refresh)'
SAVED_GROUP = 'Cached listings (OK refreshes)'
HTTP_TRACE = 'watch-guide-http.jsonl'


def native_catalog():
    rows = catalog()
    rows[1]['source_name'] = 'Fixture primary'
    rows.append(dict(source_id=ALT_SOURCE, id='alt-2', number='2', name='Fixture alternate',
                     source_name='Fixture alternate source'))
    return rows


def fixture_route(target, opening, incomplete, *, fresh=False):
    url = urlsplit(target)
    if url.path == GUIDE_PATH:
        query = parse_qs(url.query)
        try:
            start, = query['time']
            duration, = query['duration']
            start, duration = int(start), int(duration)
        except (KeyError, ValueError):
            return 400, None
        if query.get('raw') != ['false'] or start < 0 or duration not in (SLOT, 12 * SLOT):
            return 400, None
        rows = guide_rows(start, duration, opening, incomplete=incomplete)
        if fresh:
            for row in rows:
                for airing in row['Airings']:
                    airing['Title'] += FRESH_SUFFIX
        return 200, rows
    routes = {'/status': {'version': VERSION}, '/api/v1/channels': native_catalog,
              '/devices': [{'DeviceID': SOURCE, 'Channels': [{'ID': '2', 'GuideNumber': '2'}]},
                           {'DeviceID': ALT_SOURCE, 'Channels': [{'ID': 'alt-2', 'GuideNumber': '2'}]}],
              JOBS_PATH: [], '/api/v1/episodes': [], '/dvr/jobs': [], '/dvr/rules': [],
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


def write_timestamp(path):
    """Publish the event time atomically instead of using filesystem mtimes."""
    stamp = time_ns()
    temporary = path.with_suffix('.tmp')
    temporary.write_text(f'{stamp}\n')
    temporary.replace(path)
    return stamp


def serve():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Lock

    home = Path.home()
    retry = (home / 'retry-fixture').exists()
    if retry:
        from guide_fill_retry import retry_route
    if home != Path('/home/kodi') or (home / 'fixture-origin').read_text() != ORIGIN:
        raise RuntimeError('Use the disposable loopback fixture profile.')

    repair = (home / 'repair-fixture').exists()
    watch_busy = (home / 'watch-busy-fixture').exists()
    hold_guard = Lock()
    hold_done = Event()
    hold_begin = home / 'watch-fill-begin'
    hold_end = home / 'watch-fill-end'
    jobs_begin = home / 'record-refresh-jobs-begin'
    jobs_release = home / 'record-refresh-release'

    def hold_background_window(target, status):
        if (not watch_busy or status != 200 or not (home / 'arm-watch-fill').exists()
                or urlsplit(target).path != GUIDE_PATH):
            return
        with hold_guard:
            if hold_begin.exists():
                return
            write_timestamp(hold_begin)
        hold_done.wait(4.5)
        write_timestamp(hold_end)

    def hold_refresh_jobs():
        # A browse-only page can read Guide data but never jobs. Pause the
        # canonical snapshot after its Guide windows and before publication.
        with hold_guard:
            if jobs_begin.exists():
                return False
            write_timestamp(jobs_begin)
        deadline = monotonic() + 4.5
        while not jobs_release.exists() and monotonic() < deadline:
            sleep(.025)
        return jobs_release.exists()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            arrived = time_ns()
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
            initial = arrived // (SLOT * 10**9) * SLOT
            path = urlsplit(self.path).path
            phase = 'preview'
            if retry:
                status, value = retry_route(self.path, initial, repair_route)
            elif repair:
                status, value = repair_route(self.path, initial, (home / 'allow-idle-fault').exists())
            else:
                if (home / 'arm-record-refresh').exists():
                    phase = 'refresh'
                elif (home / 'positive').exists():
                    phase = 'complete'
                status, value = fixture_route(self.path, initial, phase == 'preview', fresh=phase == 'refresh')
                if phase == 'refresh' and path == JOBS_PATH and not hold_refresh_jobs():
                    status, value = 503, None
            hold_background_window(self.path, status)
            body = json.dumps(value).encode()
            trace = not retry and not repair and path in (GUIDE_PATH, JOBS_PATH)
            if trace or phase == 'refresh':
                # A fast next request must not overtake the previous write receipt.
                with hold_guard:
                    sent = None
                    try:
                        self.send_body(status, 'application/json', body)
                        sent = time_ns()
                    finally:
                        if trace:
                            receipt = dict(phase=phase, target=self.path, status=status, arrived_ns=arrived,
                                           sent_ns=sent, rows=len(value) if isinstance(value, list) else None)
                            with (home / HTTP_TRACE).open('a') as stream:
                                stream.write(json.dumps(receipt) + '\n')
            else:
                self.send_body(status, 'application/json', body)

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
    now = int(time())
    opening = now - now % SLOT
    assert SLOT - now % SLOT > 180, 'Run more than 180 seconds before the next half-hour boundary'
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
    # The foreground cold preview is four consecutive requests. The durable
    # idle fill can independently recheck the opening slot immediately after it.
    assert [int(start) for start in starts[:4]] == [opening + SLOT*i for i in range(4)], starts
    assert all(opening <= int(start) < opening + 14*24*60*60 and
               (int(start)-opening) % SLOT == 0 for start in starts[4:]), starts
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
        begin = int((home / 'watch-fill-begin').read_text())
        end = int((home / 'watch-fill-end').read_text())
        assert begin <= confirmed < end, (begin, confirmed, end)
        (home / 'watch-overlap.json').write_text(json.dumps(
            dict(fill_start_ns=begin, watch_confirmation_ns=confirmed, fill_release_ns=end), indent=2) + '\n')
        print('The selected source was confirmed while the saved Guide response was held.', flush=True)

    check_record_reappearance(home, opening, open_pane)
    assert not rpc('Player.GetActivePlayers')
    print('Record and Watch returned on the same airing after the fresh Guide refresh.', flush=True)


def check_record_reappearance(home, opening, open_pane):
    from ui import expect_focus, flag, key, label, launch, seek, wait, window

    target = opening + 2 * SLOT
    listing = 'Fixture listing 1 at slot 2'
    fresh = listing + FRESH_SUFFIX
    release = home / 'record-refresh-release'

    for _ in range(5):
        if window() == 10000:
            break
        key('Back')
    try:
        (home / 'positive').touch()
        launch('Guide')
        hub = window()
        wait(lambda: label(150) == 'Fixture listing 1 at slot 0' and not saved_guide(label)
             and not any(word in label(114) for word in ('Incomplete', 'Preparing', 'Updating', 'Loading')),
             'Initial complete Guide at Now')
        record_gate_receipt(home, 'initial-complete', target)

        for slot in (1, 2):
            expect_focus(100)
            key('Right')
            wait(lambda: label(150) == f'Fixture listing 1 at slot {slot}' and saved_guide(label),
                 f'Browse-only selection at slot {slot}')
        # Slot 5 is the extra half-hour requested by the second Right. Wait for
        # its body or saved row before arming the distinct foreground refresh.
        last = target + 3 * SLOT
        wait(lambda: browse_window_loaded(home, last), 'Last browse-only half-hour arrived')
        open_pane(hub)
        expect_focus(301)
        assert label(150) == listing and saved_guide(label)
        assert not flag('Control.IsVisible(302)'), 'Record visible on the saved page'
        record_gate_receipt(home, 'saved-pane', target)

        seek('Right', lambda: flag('Control.HasFocus(300)'), 'Saved Guide Refresh listings')
        assert label(300) == 'Refresh listings'
        (home / 'arm-record-refresh').touch()
        key('Select')
        jobs_begin = home / 'record-refresh-jobs-begin'
        wait(jobs_begin.is_file, 'Fresh Guide windows delivered and jobs response held')
        assert window() == hub and label(150) == listing and saved_guide(label)
        assert not flag('Control.IsVisible(302)'), 'Record visible before the fresh snapshot arrived'
        pending = record_gate_receipt(home, 'fresh-jobs-held', target)
        released = write_timestamp(release)

        wait(lambda: window() == hub and label(150) == fresh and not saved_guide(label),
             'Fresh canonical airing adopted in the same pane')
        wait(lambda: flag('Control.IsVisible(304)') and flag('Control.IsVisible(301)')
             and flag('Control.IsVisible(302)') and label(302) == 'Record',
             'Watch and Record controls on the fresh airing')
        adopted = record_gate_receipt(home, 'fresh-pane', target)
        assert pending['labels']['151'] == adopted['labels']['151'], 'Selected airing time changed'
        assert pending['labels']['160'] == adopted['labels']['160'], 'Selected station changed'
        assert adopted['lead_seconds'] >= SLOT
        verify_record_refresh(home, target, int(jobs_begin.read_text()), pending['observed_ns'],
                              released, adopted['observed_ns'])
        assert not re.search(r'"(?:POST|PUT|PATCH|DELETE) |/hls', (home / 'fixture.log').read_text())
    except Exception:
        try:
            record_gate_receipt(home, 'failed', target)
        except Exception as error:
            print(f'Could not capture the final Kodi observation: {error}', flush=True)
        raise
    finally:
        if not release.exists():
            write_timestamp(release)


def saved_guide(label):
    return SAVED_GROUP in label(153)


def guide_request(start):
    return f'{GUIDE_PATH}?time={start}&duration={SLOT}&raw=false'


def http_receipts(home):
    return [json.loads(line) for line in (home / HTTP_TRACE).read_text().splitlines()]


def watch_store(home):
    return home / '.kodi/userdata/addon_data/script.channelsdvr.hub/guide-preview-v1.sqlite3'


def browse_window_loaded(home, start):
    request = guide_request(start)
    return (any(row['phase'] == 'complete' and row['target'] == request and row['status'] == 200
                and row['sent_ns'] is not None for row in http_receipts(home))
            or bool(record_cache_receipt(watch_store(home), start).get('selected_rows')))


def verify_record_refresh(home, target, jobs_begin, observed, release, adopted):
    refresh = sorted((row for row in http_receipts(home) if row['phase'] == 'refresh'),
                     key=lambda row: row['arrived_ns'])
    # Only the explicit refresh can issue these four consecutive reads before jobs.
    windows = [guide_request(target + slot * SLOT) for slot in range(4)]
    assert [row['target'] for row in refresh] == [*windows, JOBS_PATH], refresh
    assert [row['rows'] for row in refresh] == [2, 2, 2, 2, 0], refresh
    assert all(row['status'] == 200 and row['sent_ns'] is not None for row in refresh), refresh
    assert all(row['sent_ns'] <= jobs_begin for row in refresh[:-1]), refresh
    assert jobs_begin <= observed < release <= refresh[-1]['sent_ns'] <= adopted, refresh


def record_gate_receipt(home, stage, target):
    from xml.etree import ElementTree as ET
    from ui import rpc

    profile = home / '.kodi/userdata/addon_data/script.channelsdvr.hub'
    settings = ET.parse(profile / 'settings.xml')
    labels = {str(ident): f'Control.GetLabel({ident})' for ident in (110, 114, 143, 150, 151, 153, 160, 300, 301, 302)}
    visible = {str(ident): f'Control.IsVisible({ident})' for ident in (300, 301, 302, 304)}
    texts = rpc('XBMC.GetInfoLabels', labels=list(labels.values()))
    flags = rpc('XBMC.GetInfoBooleans', booleans=list(visible.values()))
    now = time_ns()
    receipt = dict(stage=stage, observed_ns=now, lead_seconds=target - now // 10**9,
                   expected_airing=dict(source=SOURCE, channel='1', program=f'fixture-1-{target}', start=target),
                   settings={name: settings.findtext(f"./setting[@id='{name}']") for name in
                             ('dvr_allow_record_create', 'development_metadata_enabled', 'guide_refresh_hours',
                              'show_sync_progress')},
                   labels={ident: texts[query] for ident, query in labels.items()},
                   visible={ident: flags[query] for ident, query in visible.items()},
                   gui=rpc('GUI.GetProperties', properties=['currentwindow', 'currentcontrol']),
                   cache=record_cache_receipt(watch_store(home), target))
    with (home / 'record-gate.jsonl').open('a') as stream:
        stream.write(json.dumps(receipt) + '\n')
    return receipt


def record_cache_receipt(store, target):
    from contextlib import closing
    import sqlite3

    if not store.exists():
        return {'exists': False}
    try:
        with closing(sqlite3.connect(store.as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
            db.execute('BEGIN')
            return dict(exists=True, blocks=db.execute('SELECT count(*) FROM blocks').fetchone()[0],
                        airings=db.execute('SELECT count(*) FROM airings').fetchone()[0],
                        selected_rows=db.execute('SELECT source,channel,program,start,stop,title FROM airings '
                                                 'WHERE source=? AND channel=? AND start=?',
                                                 (SOURCE, '1', target)).fetchall(),
                        fill=db.execute('SELECT start,stage,outcome,populated FROM guide_fill_attempts '
                                        'ORDER BY start LIMIT 12').fetchall(),
                        active_claims=db.execute("SELECT count(*) FROM guide_fill_runs WHERE token<>''").fetchone()[0])
    except sqlite3.OperationalError as error:
        return dict(exists=True, error=str(error))


def fill_claim_active(home):
    from contextlib import closing
    import sqlite3

    store = watch_store(home)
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
        import ui
        from guide_fill_rpc import rpc

        # Keep the pinned harness navigation and replace its transport for
        # this driver, including calls made from the harness's helpers.
        ui.rpc = rpc
        drive(sys.argv[1])
    else:
        raise SystemExit('Use the isolated native Guide fill fixture.')
