import json
import unittest

from channels_dvr.kodi_favourites import ROOT, add_shortcut


class FavouritesTests(unittest.TestCase):
    def setUp(self):
        self.entries = []
        self.writes = []
        self.hide_writes = False

    def kodi(self, raw):
        request = json.loads(raw)
        params = request['params']
        if request['method'] == 'Favourites.GetFavourites':
            result = {'limits': {'total': len(self.entries)}}
            result['favourites'] = None
            if self.entries:
                result['favourites'] = self.entries
        else:
            assert request['method'] == 'Favourites.AddFavourite'
            self.writes.append(params)
            if not self.hide_writes:
                # Omega toggles an existing path off, regardless of label.
                matching = [row for row in self.entries if row['path'] == params['path']]
                if matching:
                    self.entries.remove(matching[0])
                else:
                    self.entries.append(params)
            result = 'OK'
        return json.dumps({'result': result})

    def test_both_fixed_paths_and_duplicate_preservation(self):
        for view in ('Guide', 'Recordings'):
            title = 'Channels DVR Hub | ' + view
            self.assertEqual(add_shortcut(self.kodi, view, title), 'favourite_added')
            self.assertEqual(self.entries[-1]['path'], ROOT + 'favourite_' + view.lower() + '.py')
            self.assertEqual(add_shortcut(self.kodi, view, 'Renamed'), 'favourite_exists')
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(len(self.entries), 2)

    def test_invalid_view_does_no_io(self):
        def unexpected(_):
            self.fail('Unsupported view reached JSON-RPC')
        self.assertEqual(add_shortcut(unexpected, 'RunScript(other.py)', 'Test'), 'favourite_unavailable')

    def test_failed_or_partial_read_does_not_toggle(self):
        for reply in ('no JSON', '{"error":{}}', '{"result":{"limits":{"total":2},"favourites":[]}}'):
            calls = []
            def execute(raw):
                calls.append(json.loads(raw)['method'])
                return reply
            self.assertEqual(add_shortcut(execute, 'Guide', 'Test'), 'favourite_unavailable')
            self.assertEqual(calls, ['Favourites.GetFavourites'])

    def test_missing_readback_never_retries(self):
        self.hide_writes = True
        self.assertEqual(add_shortcut(self.kodi, 'Guide', 'Test'), 'favourite_unavailable')
        self.assertEqual(len(self.writes), 1)

    def test_renamed_shortcut_identified_by_path(self):
        self.entries = [{'path': 'script://' + ROOT + 'favourite_recordings.py', 'title': 'My DVR'}]
        self.assertEqual(add_shortcut(self.kodi, 'Recordings', 'Recordings'), 'favourite_exists')
        self.assertEqual(self.writes, [])
