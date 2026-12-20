"""Loopback-only Guide fill replay for the disposable Kodi fixture."""

import json
from pathlib import Path
import re
import sys
from time import time
from urllib.parse import parse_qs, urlsplit

from guide_fill_fixture import SLOT, VERSION, catalog, guide_rows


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
    routes = {'/status': {'version': VERSION}, '/api/v1/channels': catalog,
              '/api/v1/jobs': [], '/api/v1/episodes': [], '/dvr/jobs': [], '/dvr/rules': [],
              '/dvr/files': {'items': [], 'total': 0}, '/dvr': {},
              '/dvr/activity': {'streams': [], 'recordings': [], 'workers': [], 'other': []}}
    if url.path not in routes:
        return 404, None
    value = routes[url.path]
    return 200, value() if callable(value) else value


def serve():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    home = Path.home()
    if home != Path('/home/kodi') or (home / 'fixture-origin').read_text() != 'http://127.0.0.1:8089':
        raise RuntimeError('Use the disposable loopback fixture profile.')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Anchor to the current half-hour. The driver rejects a replay
            # started too close to rollover.
            initial = int(time()) // SLOT * SLOT
            status, value = fixture_route(self.path, initial, not (home / 'positive').exists())
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def reject_write(self):
            self.send_error(405)

        do_POST = do_PUT = do_PATCH = do_DELETE = reject_write

    ThreadingHTTPServer(('127.0.0.1', 8089), Handler).serve_forever()


def drive(lane):
    from ui import expect_focus, fixture, flag, key, label, launch, rpc, wait, window

    fixture(lane)
    assert SLOT - int(time()) % SLOT > 100, 'Run away from the half-hour boundary'
    launch('Guide')
    hub = window()
    wait(lambda: label(114) == 'Incomplete Guide preview · Browse only', 'Cold preview notice')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 0', 'First listing')
    expect_focus(100)
    key('Down')
    wait(lambda: label(150) == 'Fixture listing 2 at slot 0', 'Second channel')
    key('Right')
    wait(lambda: label(150) == 'Fixture listing 2 at slot 1', 'Later half-hour')
    key('Select')
    assert window() == hub
    assert not flag('Control.IsVisible(301)') and not flag('Control.IsVisible(302)')
    log = Path('fixture.log').read_text()
    starts = re.findall(r'GET /devices/ANY/guide\?time=(\d+)&duration=1800&raw=false HTTP', log)
    assert len(starts) == 4 and all(int(b) - int(a) == SLOT for a, b in zip(starts, starts[1:]))
    print('Cold preview reached four exact windows with read-only navigation.', flush=True)

    for _ in range(5):
        if window() == 10000:
            break
        key('Back')
    Path('/home/kodi/positive').touch()
    launch('Guide')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 0'
         and 'Incomplete Guide preview' not in label(114), 'Canonical Guide')
    key('Right')
    wait(lambda: label(150) == 'Fixture listing 1 at slot 1', 'Future listing')
    key('Select')
    wait(lambda: flag('Control.IsVisible(301)') and flag('Control.IsVisible(302)'),
         'Watch and Record controls')
    assert not rpc('Player.GetActivePlayers')
    log = Path('fixture.log').read_text()
    assert not re.search(r'"(?:POST|PUT|PATCH|DELETE) |channels\.m3u|stream\.mpg|/hls', log)
    print('Complete replay restored the positive actions without invoking them.', flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['guide-fill']:
        serve()
    elif len(sys.argv) == 3 and sys.argv[2] == 'guide-fill':
        drive(sys.argv[1])
    else:
        raise SystemExit('Use the isolated native Guide fill fixture.')
