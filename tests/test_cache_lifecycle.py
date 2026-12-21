"""Cache scope, interruption, and admission using disposable profiles only."""
from contextlib import closing
from errno import ENOSPC
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from channels_dvr import cache_lifecycle as lifecycle
from channels_dvr.guide_disk_cache import GuideDiskCache
from channels_dvr.live_loader import MetadataLoader
from channels_dvr.operation_storage import sqlite3
from channels_dvr.recording_search_store import open_store
from test_guide_slot_fill import CONFIG, START

PROTECTED = {
    'settings.xml': b'<settings><setting id="server_origin">http://192.0.2.4:8089</setting></settings>\n',
    'favourites.xml': b'<favourites/>\n',
    'hub-bookmarks/bookmarks.json': b'bookmarks\n',
    'operation-history.sqlite3': b'local operation trail\x00',
    'guide-sync-report.txt': b'previous exported report\n',
    'guide-preview-v1.sqlite3.bak': b'user notes\n',
    'media/recording.ts': b'media sentinel\x47',
    'Database/MyVideos121.db': b'Kodi sentinel\x00',
}
SCOPE = 'a' * 64


class CacheLifecycleTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.profile = Path(scratch.name) / 'addon_data' / 'script.channelsdvr.hub'
        self.profile.mkdir(parents=True)
        self.cache = GuideDiskCache(str(self.profile))
        self.index = self.profile / lifecycle.RECORDINGS
        for name, contents in PROTECTED.items():
            path = self.profile / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(contents)

    def assert_preserved(self):
        for name, contents in PROTECTED.items():
            self.assertEqual((self.profile / name).read_bytes(), contents, name)

    def seed(self):
        self.cache.publish_block(SCOPE, START, (), START)
        with open_store(str(self.profile)) as store:
            token = 'fixture'
            bank = store.start(token)
            self.assertTrue(store.freeze(bank, token, 'fixture', 0, 0, True, False, START,
                                         publish=True, check=lambda: None))

    def test_clean_install_then_current_restart_preserves_cache_bytes(self):
        self.cache.validate()
        self.assertFalse(self.cache.path.exists())
        self.seed()
        before = self.cache.path.read_bytes(), self.index.read_bytes()
        lifecycle._VALIDATED.clear()  # Fresh interpreter validation path.
        with lifecycle.window_lease(self.profile) as root:
            lifecycle.resume_resets(root)
            other = GuideDiskCache(str(root))
            self.assertEqual(other.coverage(SCOPE, START), (START,))
            with open_store(str(root)) as store:
                self.assertTrue(store._control()[4])
        self.assertEqual((self.cache.path.read_bytes(), self.index.read_bytes()), before)
        self.assert_preserved()

    def test_upgrade_discards_incompatible_families_independently_then_rebuilds(self):
        for cache in (self.cache.path, self.index):
            with closing(sqlite3.connect(cache)) as db, db:
                db.execute('CREATE TABLE old_fixture(value)')
                db.execute('INSERT INTO old_fixture VALUES (1)')
                db.execute('PRAGMA user_version=2')
        old_index = self.index.read_bytes()
        self.assertEqual(self.cache.coverage(SCOPE, START), ())
        self.assertFalse(self.cache.path.exists())
        self.assertEqual(self.index.read_bytes(), old_index)
        with open_store(str(self.profile)) as store:
            self.assertIsNone(store.db.execute("SELECT 1 FROM sqlite_master WHERE name='old_fixture'").fetchone())
        self.seed()
        self.assertEqual(self.cache.coverage(SCOPE, START), (START,))
        self.assert_preserved()

    def test_corrupt_database_and_orphan_sidecars_are_discarded(self):
        self.cache.path.write_bytes(b'corrupt guide')
        for suffix in lifecycle.SIDECARS:
            self.cache.path.with_name(self.cache.path.name + suffix).write_bytes(b'old cache sidecar')
        self.cache.validate()
        self.assertFalse(any(member.exists() for member in lifecycle._family(self.cache.path)))
        self.index.with_name(self.index.name + '-journal').write_bytes(b'orphan')
        with open_store(str(self.profile)) as store:
            self.assertEqual(store._control()[2], 0)
        self.assertFalse(self.index.with_name(self.index.name + '-journal').exists())
        self.assert_preserved()

    def test_explicit_guide_then_all_have_exact_scope(self):
        self.seed()
        index = self.index.read_bytes()
        lifecycle.mark_reset(self.profile, lifecycle.RESET_GUIDE)
        with self.assertRaises(lifecycle.CacheBlocked):
            self.cache.validate()
        lifecycle.finish_reset(self.profile, lifecycle.RESET_GUIDE)
        self.assertFalse(self.cache.path.exists())
        self.assertEqual(self.index.read_bytes(), index)
        self.seed()
        lifecycle.mark_reset(self.profile, lifecycle.RESET_ALL)
        with self.assertRaises(lifecycle.CacheBlocked), open_store(str(self.profile)):
            self.fail('An all-cache reset admitted a search worker')
        lifecycle.finish_reset(self.profile, lifecycle.RESET_ALL)
        self.assertFalse(self.cache.path.exists() or self.index.exists())
        self.assert_preserved()

    def test_busy_connection_keeps_reset_pending_and_recovers_on_retry(self):
        self.seed()
        lifecycle.mark_reset(self.profile, lifecycle.RESET_ALL)
        with closing(sqlite3.connect(self.index)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM index_control').fetchone()
            with self.assertRaises(lifecycle.CacheBlocked):
                lifecycle.finish_reset(self.profile, lifecycle.RESET_ALL)
            self.assertTrue(self.cache.path.exists() and self.index.exists())
            self.assertTrue((self.profile / lifecycle.RESET_ALL).is_file())
        lifecycle.resume_resets(self.profile)
        self.assertFalse(self.cache.path.exists() or self.index.exists())
        self.assert_preserved()

    def test_failed_cleanup_keeps_sticky_marker_and_blocks_guide_network(self):
        self.seed()
        lifecycle.mark_reset(self.profile, lifecycle.RESET_ALL)
        unlink = lifecycle._unlink

        def out_of_space(path, directory):
            if path == self.index:
                raise OSError(ENOSPC, 'fixture')
            unlink(path, directory)

        with patch.object(lifecycle, '_unlink', side_effect=out_of_space):
            with self.assertRaises(lifecycle.CacheBlocked):
                lifecycle.finish_reset(self.profile, lifecycle.RESET_ALL)
        self.assertFalse(self.cache.path.exists())
        self.assertTrue(self.index.exists())
        self.assertTrue((self.profile / lifecycle.RESET_ALL).is_file())
        client = Mock(side_effect=AssertionError('blocked Guide reached network'))
        loader = MetadataLoader(client)
        self.addCleanup(loader.close)
        loader.request(CONFIG, START, index_owner=object(), index_ticket=object(), cache_profile=str(self.profile))
        deadline = monotonic() + 2
        result = loader.poll()
        while result is None and monotonic() < deadline:
            sleep(.01)
            result = loader.poll()
        self.assertIsNotNone(result)
        self.assertEqual(result.index_error, 'cache_validation_failed')
        client.assert_not_called()
        lifecycle.resume_resets(self.profile)
        self.seed()
        self.assert_preserved()

    def test_unsafe_family_entry_is_sticky_and_never_follows_targets(self):
        self.seed()
        other = self.profile.parent / 'outside.txt'
        other.write_bytes(b'outside')
        alias = self.cache.path.with_name(self.cache.path.name + '-wal')
        lifecycle.mark_reset(self.profile, lifecycle.RESET_ALL)
        for link in (lambda: alias.symlink_to(other), lambda: os.link(other, alias), alias.mkdir):
            link()
            lifecycle.resume_resets(self.profile)
            self.assertTrue((self.profile / lifecycle.RESET_ALL).is_file())
            self.assertTrue(self.cache.path.exists() and self.index.exists())
            self.assertEqual(other.read_bytes(), b'outside')
            if alias.is_dir():
                alias.rmdir()
            else:
                alias.unlink()
        lifecycle.resume_resets(self.profile)
        self.assertFalse(self.cache.path.exists() or self.index.exists())
        self.assert_preserved()

    @unittest.skipUnless(hasattr(os, 'fork'), 'Requires Unix process termination')
    def test_killed_reset_resumes_after_durable_intent_and_partial_unlink(self):
        for checkpoint in ('marker', lifecycle.GUIDE, lifecycle.RECORDINGS):
            with self.subTest(checkpoint=checkpoint):
                self.seed()
                child = os.fork()
                if child == 0:
                    try:
                        with lifecycle.window_lease(self.profile):
                            lifecycle.mark_reset(self.profile, lifecycle.RESET_ALL)
                            if checkpoint == 'marker':
                                os._exit(89)
                            unlink = lifecycle._unlink

                            def kill(path, directory):
                                unlink(path, directory)
                                if path.name == checkpoint:
                                    os._exit(89)

                            lifecycle._unlink = kill
                            lifecycle.finish_reset(self.profile, lifecycle.RESET_ALL)
                    finally:
                        os._exit(90)
                self.assertEqual(os.waitpid(child, 0)[1], 89 << 8)
                self.assertTrue((self.profile / lifecycle.RESET_ALL).exists())
                with lifecycle.window_lease(self.profile) as root:
                    lifecycle.resume_resets(root)
                    self.assertFalse(self.cache.path.exists() or self.index.exists())
                self.assert_preserved()

    def test_other_window_and_cache_worker_cannot_take_reset_ownership(self):
        self.seed()
        with lifecycle.window_lease(self.profile):
            with self.assertRaises(lifecycle.CacheBlocked), lifecycle.window_lease(self.profile):
                self.fail('Another Hub window acquired the same profile')
            lifecycle.mark_reset(self.profile, lifecycle.RESET_GUIDE)
            with lifecycle._lock(self.profile / 'hub-guide-cache.lock', shared=True):
                with self.assertRaises(lifecycle.CacheBlocked):
                    lifecycle.finish_reset(self.profile, lifecycle.RESET_GUIDE)
            lifecycle.finish_reset(self.profile, lifecycle.RESET_GUIDE)
        self.assert_preserved()
