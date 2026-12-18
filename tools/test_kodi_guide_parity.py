"""Read-only Guide parity server and D-pad driver for the isolated native harness.

Copy this to both server.py and guide_parity.py in the fixture directory. Copy
tests/guide_parity_fixture.py beside it and use the harness's existing ui.py.
"""

import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit

from guide_parity_fixture import VERSION, catalog, guide_rows


ORIGIN = 'http://127.0.0.1:8089'


def fixture_route(target):
    url = urlsplit(target)
    if url.path == '/devices/ANY/guide':
        query = parse_qs(url.query)
        try:
            start, = query['time']
            duration, = query['duration']
            start, duration = int(start), int(duration)
        except (KeyError, ValueError):
            return 400, None
        if query.get('raw') != ['false'] or start < 0 or duration not in (1800, 21600):
            return 400, None
        return 200, guide_rows(start, duration)
    routes = {'/status': {'version': VERSION}, '/api/v1/channels': catalog(),
              '/api/v1/jobs': [], '/api/v1/episodes': [], '/dvr/jobs': [], '/dvr/rules': [],
              '/dvr/files': {'items': [], 'total': 0}, '/dvr': {},
              '/dvr/activity': {'streams': [], 'recordings': [], 'workers': [], 'other': []}}
    return (200, routes[url.path]) if url.path in routes else (404, None)


def serve():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    home = Path.home()
    if home != Path('/home/kodi') or (home / 'fixture-origin').read_text() != ORIGIN:
        raise RuntimeError('Use the disposable loopback fixture profile.')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, value = fixture_route(self.path)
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
    from ui import choose, expect_focus, fixture, flag, focused, key, label, launch, rpc, seek, step, wait, window

    fixture(lane)
    launch('Guide')
    wait(lambda: label(150) == 'Fixture B only', 'Grouped Guide used source B listings')
    expect_focus(100)
    assert label(126) == 'Multiple sources'
    assert all(label(120 + i).startswith(number + ' ')
               for i, number in enumerate(('2.1', '2.2', '2.3', '2.4', '2.5', '2.10')))
    origin = label(150), label(151), label(160)
    assert 'Fixture HDHR B' in origin[2]
    key('Down')
    wait(lambda: 'complement' in label(150), 'Second grouped station shows a delivered complement')
    key('Down')
    wait(lambda: label(150) == 'Fixture B wins', 'DVR encounter order selected the first 2.3 title')
    key('Select')
    assert not flag('Control.IsVisible(301)') and not flag('Control.IsVisible(302)')
    key('Back')
    expect_focus(100)
    key('Up')
    key('Up')
    wait(lambda: label(150) == origin[0], 'Returned to the selected group')
    step('Grouped stations, distinct minor numbers, exact source caption and conflict controls.')

    key('Select')
    seek('Right', lambda: focused(304), 'Guide More')
    key('Select')
    wait(lambda: window() == 12000, 'Guide More menu')
    choose('Search programmes')
    expect_focus(306)
    key('Select')
    wait(lambda: window() in (12000, 10103), 'Search input')
    if window() == 12000:
        choose('Enter search', partial=True)
    wait(lambda: window() == 10103, 'Search keyboard')
    rpc('Input.SendText', text='Fixture A conflicting', done=True)
    expect_focus(100)
    query = label(112)
    for _ in range(16):
        if not focused(100):
            break
        key('pagedown')
        key('Down')
    assert not focused(100)
    seek('Right', lambda: focused(302), 'Show in Guide')
    key('Select')
    expect_focus(100)
    assert label(150) == 'Fixture A conflicting'
    assert 'By source' in label(153) and 'Fixture HDHR A' in label(160)
    key('Back')
    expect_focus(201)
    key('Back')
    expect_focus(302)
    assert label(112) == query
    key('Back')
    expect_focus(304)
    assert (label(150), label(151), label(160)) == origin
    step('Search revealed the other exact source, and Back restored Search and grouped Guide focus.')

    assert not rpc('Player.GetActivePlayers')
    log = Path('fixture.log').read_text()
    assert ' /devices/ANY/guide?' in log
    assert not re.search(r'"(?:POST|PUT|PATCH|DELETE) |channels\.m3u|stream\.mpg|/hls', log)


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == 'guide-parity':
        serve()
    elif len(sys.argv) == 3 and sys.argv[2] == 'guide-parity':
        drive(sys.argv[1])
    else:
        raise SystemExit('Use the isolated native Guide parity harness.')
