from email.message import Message
import io
import json
from pathlib import Path
from time import monotonic
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from channels_dvr import recording_thumbnail as thumbnail

ORIGIN = 'http://dvr.example:8089'
EPISODE = '/api/v1/episodes/12'
IMAGE = '/dvr/files/12/preview.jpg'
JPEG = b'\xff\xd8\xff\xe0\xff\xd9'


class Response(io.BytesIO):
    def __init__(self, url, mime, content, status=200):
        super().__init__(content)
        self.headers = Message()
        self.headers['Content-Type'] = mime
        self.status, self.url = status, url

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request.full_url, request.get_method(), timeout))
        return next(self.responses)


class ThumbnailTests(unittest.TestCase):
    def read(self, *, episode_id=12, url=IMAGE, data=JPEG, mime='image/jpeg',
             response_url=ORIGIN + IMAGE, status=200, timeout=1):
        episode = json.dumps({'id': episode_id, 'thumbnail_url': url,
                              'path': 'not used', 'image_url': 'https://poster.example/private'}).encode()
        opener = Opener([Response(ORIGIN + EPISODE, 'application/json', episode),
                         Response(response_url, mime, data, status)])
        output = thumbnail.fetch(ORIGIN, '12', monotonic()+timeout, lambda: False, opener=opener)
        return output, [(route, verb) for route, verb, _ in opener.requests]

    def test_exact_episode_then_exact_relative_or_absolute_jpeg(self):
        for url in (IMAGE, ORIGIN + IMAGE):
            self.assertEqual(self.read(url=url), (JPEG, [(ORIGIN+EPISODE, 'GET'), (ORIGIN+IMAGE, 'GET')]))

    def test_inexact_ids_and_paths_do_not_reach_artwork(self):
        for changes in ({'episode_id': True}, {'episode_id': 13}, {'url': IMAGE + '?token=secret'},
                        {'url': 'https://external.example' + IMAGE}, {'url': '//dvr.example:8089' + IMAGE},
                        {'url': '/dvr/files/13/preview.jpg'}):
            self.assertEqual(self.read(**changes), (None, [(ORIGIN+EPISODE, 'GET')]), changes)

    def test_refuses_redirect_target_status_other_mime_invalid_jpeg_and_over_cap(self):
        for changes in ({'response_url': 'https://external.example/x'}, {'status': 302},
                        {'mime': 'text/html'}, {'data': b'not JPEG'}, {'data': JPEG + b'x'*thumbnail._MAX_ART}):
            self.assertEqual(self.read(**changes)[0], None, changes)
        self.assertEqual(self.read(timeout=-1), (None, []))

    def test_scoped_temp_exists_only_during_display_and_poster_passes_through(self):
        visited = []
        def show(path):
            visited.append(path)
            self.assertEqual(Path(path).read_bytes(), JPEG)
            return 'result'
        self.assertEqual(thumbnail.display(JPEG, 'poster', show), 'result')
        self.assertFalse(Path(visited[0]).exists())
        self.assertEqual(thumbnail.display(None, 'poster', lambda value: value), 'poster')
        with patch.object(thumbnail.tempfile, 'NamedTemporaryFile', side_effect=OSError):
            self.assertEqual(thumbnail.display(JPEG, 'poster', lambda value: value), 'poster')

    def test_only_current_recording_verifies_selection_after_worker(self):
        row = NS(children=())
        config = NS(origin=ORIGIN, namespace='test')
        recording = NS(id='12', namespace='test', provenance='dvr')
        window = NS(view='Recordings', library=NS(selected=row, selected_recording=lambda: recording),
                    _recording_ui=NS(_current_config=lambda: config), _live_session=NS(_generation=0),
                    _closed=False, _owns_input=lambda: True, t=lambda key: key)
        closed = []
        progress = NS(create=lambda *_: None, close=lambda: closed.append(True), iscanceled=lambda: False)
        gui = NS(DialogProgress=lambda: progress)
        with patch.object(thumbnail, 'fetch', return_value=JPEG) as fetch:
            self.assertEqual(thumbnail.lookup(window, row, gui), (True, JPEG))
            fetch.assert_called_once()
        self.assertEqual(closed, [True])
        def changed(*_):
            window._live_session._generation += 1
            return JPEG
        with patch.object(thumbnail, 'fetch', side_effect=changed):
            self.assertFalse(thumbnail.lookup(window, row, gui)[0])
        with patch.object(thumbnail, 'fetch') as fetch:
            recording.provenance = 'import'
            self.assertEqual(thumbnail.lookup(window, row, gui), (True, None))
            fetch.assert_not_called()
