"""Profile, scope, limit and cancellation checks for whole-recording title search."""
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from channels_dvr.metadata_http import MetadataError
from channels_dvr.recording_search_index import RecordingSearchIndex
from channels_dvr.recording_search_store import CACHE_NAME

BUILD = '2026.10.24.0621'
NEXT = '2026.10.25.0621'
NOW = 1800000000
ORIGIN = 'http://dvr.example:8089'


def config(origin=ORIGIN, namespace='synthetic'):
    return SimpleNamespace(origin=origin, namespace=namespace, expected_version=BUILD)


class Provider:
    def __init__(self, total):
        self.total = total
        self.build = BUILD
        self.calls = []
        self.offline = False
        self.override = {}
        self.hook = lambda operation, origin, offset: None
        self.payload_bytes = 100
        self.title = lambda i: 'Title %d' % i

    def client(self, origin, **bounds):
        outer = self
        assert bounds['request_budget'] <= 31 and bounds['timeout'] == 2
        assert bounds['max_bytes'] <= 512 * 1024

        class Client:
            receipts = ()

            def check(self, kind, size=0, offset=0):
                outer.calls.append((origin, kind, size, offset, get_ident()))
                self.receipts = ({'bytes': outer.payload_bytes},)
                outer.hook(kind, origin, offset)
                if outer.offline:
                    raise MetadataError('http_error', 503)

            def verify_status(self):
                self.check('status')
                return {'version': outer.build, 'identity_verified': True}

            def files_page(self, limit, offset):
                self.check('files', limit, offset)
                items = []
                for i in range(offset, min(offset + limit, outer.total)):
                    items.append(outer.override.get(i, {
                        'ID': str(i), 'CreatedAt': NOW - i, 'Completed': True, 'Processed': True,
                        'Duration': 42, 'Path': '/vol/private-path/x.mp4',
                        'Airing': {'Title': 'Stüdio Prime', 'EpisodeTitle': outer.title(i),
                                   'ProgramID': 'EP0000123', 'Image': 'https://art.example/private-image',
                                   'Summary': 'private-description'},
                        'Credentials': 'private-token',
                    }))
                return {'items': items, 'total': outer.total}
        return Client()


class FullRecordingIndexTests(TestCase):
    def setUp(self):
        self.profile = TemporaryDirectory()
        self.addCleanup(self.profile.cleanup)
        self.path = Path(self.profile.name) / CACHE_NAME
        self.owner = get_ident()
        self.wall = NOW

    def new(self, provider):
        index = RecordingSearchIndex(self.profile.name, client_factory=provider.client, wall=lambda: self.wall)
        self.addCleanup(index.close)
        return index

    def wait(self, index, *, query=None, building=False, seconds=20):
        end = monotonic() + seconds
        while monotonic() < end:
            found = index.poll()
            if found is not None and found.building is building and (query is None or found.query == query):
                return found
            sleep(.01)
        self.fail('timed out waiting for index publication')

    def test_10000_literal_results_persist_without_sensitive_payload_or_another_fetch(self):
        provider = Provider(10000)
        provider.title = lambda i: '１２３_% finale' if i == 9999 else 'Title %d' % i
        index = self.new(provider)
        self.assertFalse(self.path.exists())  # Nothing at startup.
        self.assertFalse(index.request(config(), BUILD, '   '))
        self.assertFalse(self.path.exists())
        self.assertTrue(index.request(config(), BUILD, '123_% STÜDIO'))
        result = self.wait(index)
        self.assertEqual((result.indexed, result.total, result.complete, result.status),
                         (10000, 10000, True, 'ready'))
        row, = result.items
        self.assertEqual((row.id, row.title, row.namespace, row.progress_program),
                         ('9999', '１２３_% finale', 'synthetic', 'EP0000123'))
        self.assertIsNone(row.duration)
        self.assertFalse(row.watched_known)
        self.assertTrue(all(ident != self.owner for _, _, _, _, ident in provider.calls))
        self.assertLess(len(provider.calls), 125)
        payload = self.path.read_bytes()
        for private in (b'private-path', b'art.example', b'private-description',
                        b'private-token', b'dvr.example', b'123_% ST'):
            self.assertNotIn(private, payload)
        index.close()
        reread = self.new(provider)
        calls = len(provider.calls)
        self.assertTrue(reread.request(config('http://DVR.EXAMPLE.:8089/'), BUILD, 'finale'))
        self.assertEqual(self.wait(reread).items, result.items)
        self.assertEqual(len(provider.calls), calls)

    def test_50000_exact_and_larger_library_distinguish_index_and_results_cap(self):
        provider = Provider(50000)
        index = self.new(provider)
        self.assertTrue(index.request(config(), BUILD, 'title'))
        result = self.wait(index)
        self.assertEqual((result.indexed, result.total, result.complete, result.truncated),
                         (50000, 50000, True, True))
        self.assertEqual(len(result.items), 100)
        self.assertLessEqual(len(provider.calls), 580)
        provider.total = 51050
        self.assertTrue(index.request(config(), BUILD, 'title 50500', refresh=True))
        result = self.wait(index, query='title 50500')
        # Preserve the prior complete snapshot, but unmistakably mark it stale
        # and report this attempt hit its budget. It must not claim 51,050 found.
        self.assertEqual((result.total, result.complete, result.limited, result.stale, result.status),
                         (50000, True, True, True, 'limit'))
        # Isolated scope without a complete prior read shows the bounded stage.
        self.assertTrue(index.request(config(namespace='separate'), BUILD, 'title'))
        result = self.wait(index, query='title')
        self.assertEqual((result.indexed, result.total, result.complete, result.status),
                         (50000, 51050, False, 'limit'))
        self.assertLess(self.path.stat().st_size, 64 * 1024 * 1024)

    def test_empty_metadata_success_replaces_previous_while_offline_keeps_it_stale(self):
        provider = Provider(5)
        index = self.new(provider)
        self.assertTrue(index.request(config(), BUILD, 'title'))
        self.assertTrue(self.wait(index).complete)
        provider.offline = True
        index.request(config(), BUILD, 'title', refresh=True)
        old = self.wait(index)
        self.assertEqual((len(old.items), old.indexed, old.total, old.stale, old.status),
                         (5, 5, 5, True, 'unavailable'))
        index.request(config(), BUILD, 'title 1')
        self.assertTrue(self.wait(index).stale)  # Remember the failed refresh for subsequent queries.
        # An identical ID and build do not make a different origin the same source.
        index.request(config('http://other.example:8089'), BUILD, 'title')
        isolated = self.wait(index)
        self.assertEqual((isolated.items, isolated.indexed, isolated.total, isolated.stale),
                         ((), 0, None, False))
        # Nor can another build reuse that previous index.
        index.request(config(), NEXT, 'title')
        self.assertEqual(self.wait(index).items, ())
        provider.offline = False
        provider.total = 0
        index.request(config(), BUILD, 'title', refresh=True)
        empty = self.wait(index)
        self.assertEqual((empty.items, empty.total, empty.complete, empty.status),
                         ((), 0, True, 'ready'))

    def test_fail_closed_on_head_shift_and_quarantine_cross_page_and_invalid_rows(self):
        provider = Provider(301)
        provider.override[200] = {'ID': '50', 'CreatedAt': NOW, 'Airing': {'Title': 'duplicate'}}
        provider.override[201] = {'ID': '201', 'CreatedAt': NOW, 'Airing': {'Title': '/sensitive/path'}}
        index = self.new(provider)
        index.request(config(), BUILD, 'duplicate')
        result = self.wait(index)
        self.assertEqual((result.indexed, result.total, result.complete, result.status, result.items),
                         (298, 301, False, 'partial', ()))
        index.request(config(), BUILD, 'title 50')
        self.assertNotIn('50', [r.id for r in self.wait(index).items])
        self.assertNotIn(b'/sensitive/path', self.path.read_bytes())
        with sqlite3.connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT id FROM index_recordings WHERE id=?', ('50',)).fetchone())
        def changed(kind, origin, offset):
            if kind == 'files' and offset == 300:
                provider.override[0] = {'ID': '0', 'CreatedAt': NOW, 'Airing': {'Title': 'changed head'}}
        provider.hook = changed
        index.request(config(), BUILD, 'changed head', refresh=True)
        result = self.wait(index)
        self.assertEqual((result.items, result.status, result.stale), ((), 'changed', True))

    def test_seen_only_and_in_page_duplicate_identities_are_both_quarantined(self):
        provider = Provider(650)
        malformed = {'ID': '0', 'CreatedAt': NOW}
        repeated = {'ID': '350', 'CreatedAt': NOW, 'Airing': {'Title': 'Same duplicate'}}
        provider.override.update({
            0: malformed,
            100: {'ID': '0', 'CreatedAt': NOW, 'Airing': {'Title': 'Previously invalid'}},
            350: repeated,
            399: repeated,
        })
        index = self.new(provider)
        index.request(config(), BUILD, 'synthetic')
        result = self.wait(index)
        self.assertEqual((result.indexed, result.total, result.complete, result.status),
                         (646, 650, False, 'partial'))
        with sqlite3.connect(self.path) as db:
            saved = db.execute("SELECT COUNT(*) FROM index_recordings WHERE id IN ('0','350')").fetchone()
        self.assertEqual(saved, (0,))

    def test_new_query_during_scan_does_not_restart_and_switch_fences_receipts(self):
        provider = Provider(310)
        entered, release = Event(), Event()
        other = 'http://another.example:8089'
        def pause(kind, origin, offset):
            if kind == 'files' and offset == 100 and origin == ORIGIN:
                entered.set()
                self.assertTrue(release.wait(5))
        provider.hook = pause
        index = self.new(provider)
        index.request(config(), BUILD, 'title 1')
        self.assertTrue(entered.wait(5))
        index.request(config(), BUILD, 'title 309')
        release.set()
        final = self.wait(index, query='title 309')
        self.assertEqual([r.id for r in final.items], ['309'])
        self.assertEqual(sum(1 for _, kind, size, offset, _ in provider.calls
                             if kind == 'files' and size == 100 and offset == 0), 1)
        entered.clear()
        release.clear()
        index.request(config(), BUILD, 'title 1', refresh=True)
        self.assertTrue(entered.wait(5))
        index.request(config(other, 'other-scope'), BUILD, 'title 309')
        release.set()
        final = self.wait(index, query='title 309')
        self.assertEqual([r.namespace for r in final.items], ['other-scope'])

    def test_expired_complete_rebuilds_once_then_failed_refresh_has_cooldown(self):
        provider = Provider(5)
        first = self.new(provider)
        first.request(config(), BUILD, 'title')
        self.wait(first)
        first.close()
        self.wall += 86401
        provider.offline = True
        second = self.new(provider)
        self.assertTrue(second.request(config(), BUILD, 'title'))
        result = self.wait(second)
        self.assertTrue(result.stale)
        self.assertTrue(result.complete)
        self.assertEqual(result.status, 'unavailable')
        calls = len(provider.calls)
        self.assertTrue(second.request(config(), BUILD, 'title 1'))
        self.assertTrue(self.wait(second).stale)
        self.assertEqual(len(provider.calls), calls)
        provider.offline = False
        self.assertTrue(second.request(config(), BUILD, 'title', refresh=True))
        self.assertFalse(self.wait(second).stale)
        self.assertGreater(len(provider.calls), calls)

    def test_all_invalid_rows_have_known_total_but_never_claim_empty_complete(self):
        provider = Provider(3)
        provider.title = lambda i: 'https://private.example/media'
        index = self.new(provider)
        index.request(config(), BUILD, 'media')
        result = self.wait(index)
        self.assertEqual((result.indexed, result.total, result.complete, result.status, result.items),
                         (0, 3, False, 'partial', ()))
        index.request(config(), BUILD, 'private')
        self.assertEqual(self.wait(index).total, 3)
        self.assertNotIn(b'https://private.example', self.path.read_bytes())

    def test_wire_budget_honors_deferred_page_limit_at_next_get(self):
        provider = Provider(700)
        with patch('channels_dvr.recording_search_index.MAX_WIRE_BYTES', 350):
            index = self.new(provider)
            index.request(config(), BUILD, 'title')
            result = self.wait(index)
            self.assertEqual((result.indexed, result.total, result.complete, result.status),
                             (200, 700, False, 'limit'))
            self.assertEqual(len(provider.calls), 4)
