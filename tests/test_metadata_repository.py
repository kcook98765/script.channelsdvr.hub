"""Synthetic worker-boundary tests: no HTTP opener, Kodi, configuration or GUI."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, fields, replace
import json
import unittest
from unittest.mock import patch

from channels_dvr import metadata_models as dto
from channels_dvr.live_loader import LoadResult
from channels_dvr.live_session import LiveDataSession
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import MetadataBatch
from channels_dvr.metadata_repository import (
    DevelopmentSnapshot, MetadataClient, collect_recordings, load_metadata,
    safe_snapshot_summary,
)
from channels_dvr.normalization import DataState

NOW = 1_800_000_000


def channel(source: str = "source-a", *, hidden: bool = False,
            station: str | None = "station") -> dict[str, object]:
    # Qualified EPG fixtures intentionally include a nonempty public station ID.
    row: dict[str, object] = dict(id="001", source_id=source, number="07.1",
                                  name="Synthetic", hidden=hidden)
    if station is not None:
        row["station_id"] = station
    return row


def guide(source: str = "source-a", *, start: int = NOW, duration: int = 7200,
          title: str = "Synthetic", station: str | None = "station") -> dict[str, object]:
    key: dict[str, object] = {"DeviceID": source, "ChannelID": "001"}
    if station is not None:
        key["Station"] = station
    return {"Channel": key,
            "Airings": [{"ProgramID": "program", "Title": title,
                         "Time": start, "Duration": duration}]}


def file_row(identity: str = "file", *, title: str = "Synthetic") -> dict[str, object]:
    return {"ID": identity, "CreatedAt": NOW, "Duration": 900,
            "Airing": {"Title": title}}


def page(*rows: object, total: int = 0) -> dict[str, object]:
    return {"items": list(rows), "total": total}


class FakeClient:
    namespace = "synthetic"

    def __init__(self) -> None:
        self.status: object = {"identity_verified": True, "version": "2026.08.07.0346"}
        self.channels: object = [channel()]
        self.pages: list[object] = [page()]
        self.windows: list[object] = [[]]
        self.jobs: object = []
        self.calls: list[tuple[str, int, int]] = []

    @staticmethod
    def result(value: object) -> object:
        if isinstance(value, Exception):
            raise value
        return value

    def verify_status(self) -> object:
        self.calls.append(("status", 0, 0))
        return self.result(self.status)

    def public_channels(self) -> object:
        self.calls.append(("channels", 0, 0))
        return self.result(self.channels)

    def guide_window(self, time_s: int, duration: int = 1800) -> object:
        self.calls.append(("guide", time_s, duration))
        return self.result(self.windows.pop(0))

    def files_page(self, limit: int = 100, offset: int = 0) -> object:
        self.calls.append(("files", limit, offset))
        return self.result(self.pages.pop(0))

    def scheduled_jobs(self) -> object:
        self.calls.append(("jobs", 0, 0))
        return self.result(self.jobs)


class RecordingProgressTests(unittest.TestCase):
    def snapshot(self, files, episodes, *, namespace='alpha'):
        class ProgressClient(FakeClient):
            def recording_episodes(self):
                self.calls.append(('episodes', 0, 0))
                return self.result(episodes)
        client = ProgressClient()
        client.namespace = namespace
        client.pages = [page(*files, total=len(files))]
        return load_metadata(client, time_s=NOW), client

    @staticmethod
    def file(identity, **kwargs):
        row = file_row(identity)
        row['Airing']['ProgramID'] = 'program-' + identity
        return dict(row, **dict({'Completed': True, 'Processed': True}, **kwargs))

    @staticmethod
    def episode(identity, **kwargs):
        return dict(dict(id=identity, program_id='program-' + identity, duration=900,
                         watched=False, playback_time=68, source='recordings'), **kwargs)

    def test_exact_progress_join_keeps_raw_hint_and_normal_library(self):
        first = self.file('yes', PlaybackTime=4)
        files = [first, self.file('wrong'), self.file('watched'), self.file('zero'),
                 self.file('out'), self.file('near', Duration=10), self.file('duplicate'),
                 self.file('import'), self.file('busy', Recording=True),
                 self.file('unfinished', Completed=False), self.file('unprocessed', Processed=False)]
        episodes = [self.episode('yes'), self.episode('wrong', program_id='program-other'),
                    self.episode('watched', watched=True), self.episode('zero', playback_time=0),
                    self.episode('out', playback_time=900), self.episode('near'),
                    self.episode('duplicate'), self.episode('duplicate'),
                    self.episode('import', source='imports'), self.episode('busy'),
                    self.episode('unfinished'), self.episode('unprocessed')]
        snapshot, client = self.snapshot(files, episodes)
        self.assertEqual(client.calls.count(('episodes', 0, 0)), 1)
        self.assertEqual(snapshot.recordings.state, DataState.READY)
        self.assertEqual(len(snapshot.recordings.items), len(files))
        joined, = [r for r in snapshot.recordings.items if r.continue_position is not None]
        self.assertEqual((joined.namespace, joined.id, joined.continue_position, joined.resume),
                         ('alpha', 'yes', 68, 4))
        self.assertFalse(joined.watched_known)
        self.assertEqual(joined.provenance, 'unknown')

    def test_absent_watched_bool_or_invalid_time_do_not_qualify(self):
        for patch in (dict(watched=None), dict(watched=0), dict(playback_time=True),
                      dict(playback_time='10'), dict(playback_time=1.5), dict(duration=None)):
            with self.subTest(patch=patch):
                snapshot, _ = self.snapshot([self.file('same')], [self.episode('same', **patch)])
                self.assertIsNone(snapshot.recordings.items[0].continue_position)

    def test_duplicate_file_and_independent_outage_fail_closed(self):
        row = self.file('same')
        snapshot, _ = self.snapshot([row, row], [self.episode('same')])
        self.assertIsNone(snapshot.recordings.items[0].continue_position)
        for bad in (MetadataError('http_error', 503), {'items': [self.episode('same')]},
                    [self.episode('same'), 'not a row']):
            snapshot, _ = self.snapshot([row], bad)
            self.assertEqual(snapshot.recordings.state, DataState.READY)
            self.assertIsNone(snapshot.recordings.items[0].continue_position)
            self.assertIn('recording_progress_unavailable', snapshot.recordings.warnings)

    def test_malformed_progress_preserves_good_positions_and_reports_incomplete(self):
        files = [self.file('yes'), self.file('bad'), self.file('zero'), self.file('watched')]
        episodes = [self.episode('yes'), self.episode('bad', duration=10 ** 400),
                    self.episode('zero', playback_time=0),
                    self.episode('watched', watched=True, playback_time=900)]
        snapshot, _ = self.snapshot(files, episodes)
        self.assertEqual(snapshot.recordings.state, DataState.READY)
        self.assertIn('recording_progress_incomplete', snapshot.recordings.warnings)
        self.assertEqual([r.continue_position for r in snapshot.recordings.items],
                         [68, None, None, None])

        for clean in ([], episodes[2:]):
            snapshot, _ = self.snapshot(files, clean)
            self.assertNotIn('recording_progress_incomplete', snapshot.recordings.warnings)
            self.assertTrue(all(r.continue_position is None for r in snapshot.recordings.items))

    def test_overlapping_file_ids_join_only_to_the_current_server(self):
        files = [self.file('same')]
        for namespace, position in (('alpha', 68), ('beta', 89)):
            snapshot, _ = self.snapshot(files, [self.episode('same', playback_time=position)],
                                        namespace=namespace)
            record, = snapshot.recordings.items
            self.assertEqual((record.namespace, record.continue_position), (namespace, position))

    def test_default_recording_budget_allows_complete_inventory_only(self):
        class ProgressClient(FakeClient):
            def recording_episodes(self):
                self.calls.append(('episodes', 0, 0))
                return [RecordingProgressTests.episode('0')]

        for total in (146, 401, 1000, 1001, 1600, 1601, 5000, 5001, 10000, 50000):
            with self.subTest(total=total):
                client = ProgressClient()
                read = 300 if total > 5000 else min(total, 1600)
                client.windows = [[] for _ in range(4)]
                client.pages = [
                    page(*(self.file(str(i)) for i in range(offset, min(offset + 100, read))),
                         total=total)
                    for offset in range(0, read, 100)
                ]
                snapshot = load_metadata(client, time_s=NOW, guide_windows=4)
                batch = snapshot.recordings
                self.assertLessEqual(len(client.calls), 24)
                self.assertIn(("jobs", 0, 0), client.calls)
                self.assertEqual(len(batch.items), read)
                self.assertEqual([call for call in client.calls if call[0] == 'files'],
                                 [('files', 100, offset) for offset in range(0, read, 100)])
                ready = total <= 1600
                self.assertEqual(batch.state, DataState.READY if ready else DataState.PARTIAL)
                self.assertEqual(client.calls.count(('episodes', 0, 0)), int(ready))
                self.assertEqual([r.id for r in batch.items if r.continue_position is not None],
                                 ['0'] if ready else [])
                self.assertEqual('files_page_limit' in batch.warnings, not ready)

    def test_reloaded_or_other_dvr_does_not_inherit_progress_with_same_id(self):
        row = self.file('same')
        first, _ = self.snapshot([row], [self.episode('same')])
        self.assertEqual(first.recordings.items[0].continue_position, 68)
        for namespace in ('alpha', 'beta'):
            second, _ = self.snapshot([row], [], namespace=namespace)
            self.assertIsNone(second.recordings.items[0].continue_position)

    def test_local_history_does_not_restore_a_position_lost_in_fresh_progress(self):
        from channels_dvr.hub_bookmarks import BookmarkScope, HubBookmarks, decode_bookmarks, encode_bookmarks
        from channels_dvr.library import LibraryBrowser, recording_key

        file = self.file('same', PlaybackTime=42)
        first, _ = self.snapshot([file], [self.episode('same')])
        saved, = first.recordings.items
        source = BookmarkScope('alpha', '0' * 64)
        key = recording_key(saved)
        history = HubBookmarks(source, recordings_category='Continue', recording_selection=key)
        raw = encode_bookmarks(history)
        restored = decode_bookmarks(source, raw)
        self.assertEqual(saved.continue_position, 68)
        self.assertEqual(restored.matching_recording_row(source, [repr(key)]), repr(key))
        for episode in (self.episode('same', playback_time='68'),
                        self.episode('same', playback_time=900),
                        self.episode('same', watched=True), self.episode('other')):
            with self.subTest(episode=episode):
                fresh, _ = self.snapshot([file], [episode])
                browser = LibraryBrowser(fresh.recordings.items)
                browser.set_mode('Continue')
                self.assertEqual(browser.rows(), ())
                self.assertIsNone(restored.matching_recording_row(source, (row.id for row in browser.rows())))
                self.assertEqual(encode_bookmarks(restored), raw)
                browser.set_mode('Recent')
                self.assertEqual(browser.selected_recording().resume, 42)
                self.assertIsNone(browser.selected_recording().continue_position)


class MediaArtworkAdmissionTests(unittest.TestCase):
    def test_each_media_feed_retains_only_exact_accepted_artwork(self):
        version = FakeClient().status['version']
        session = LiveDataSession('synthetic', version, clock=lambda: NOW)

        def load(generation, *, records=True, jobs=True, guide_ok=True, other_version=False):
            client = FakeClient()
            if other_version:
                client.status = dict(client.status, version='2026.10.24.0621')
            row = file_row()
            row['Airing']['Image'] = '/recording.png'
            client.pages = [page(row, total=1) if records else MetadataError('outage')]
            client.windows = [[guide()] if guide_ok else MetadataError('outage')]
            client.jobs = (([dict(id='job', name='Job', start_time=NOW,
                                  end_time=NOW+1800, item={'image_url':'/job.png'})]
                            if jobs is True else []) if jobs is not False else MetadataError('outage'))
            snapshot = replace(load_metadata(client, time_s=NOW), fetched_at=NOW)
            session.begin(generation, NOW, 1)
            session.apply(LoadResult(generation, NOW, 1, snapshot, None))
            return snapshot

        load(1, jobs=False)
        first = session.media_artwork('Recordings')
        self.assertIn('/recording.png', first.references.values())
        self.assertIsNone(session.media_artwork('DVR'))
        load(2, records=False, guide_ok=False)
        self.assertIs(session.media_artwork('Recordings'), first)
        self.assertIn('/job.png', session.media_artwork('DVR').references.values())
        load(3, jobs=None)
        self.assertNotIn('/job.png', session.media_artwork('DVR').references.values())
        self.assertEqual(session.jobs().items, ())
        load(4, guide_ok=False, other_version=True)
        self.assertIsNone(session.media_artwork('DVR'))
        self.assertIsNone(session.media_artwork('Recordings'))


class ListingAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.client = FakeClient()
        self.client.channels = [channel('source-a'), channel('source-b')]
        self.session = LiveDataSession(self.client.namespace, self.client.status['version'],
                                       clock=lambda: self.now)

    def apply(self, generation, windows, files):
        self.client.windows = list(windows)
        self.client.pages = [files]
        with patch('channels_dvr.metadata_repository.time.time', return_value=self.now):
            snapshot = load_metadata(self.client, time_s=NOW, guide_windows=2)
        self.session.begin(generation, NOW, 2)
        self.assertTrue(self.session.apply(LoadResult(generation, NOW, 2, snapshot, None)))
        return snapshot

    def test_first_incomplete_multisource_guide_does_not_hide_complete_recordings(self):
        first = self.apply(1, ([guide('source-a'), guide('source-b')],
                               [guide('source-a'), guide('temporarily-unlisted')]),
                           page(file_row('first'), total=1))
        self.assertEqual((first.events.state, self.session.guide().state),
                         (DataState.PARTIAL, DataState.PARTIAL))
        self.assertFalse(self.session.guide().can_browse)
        self.assertIsNone(self.session.guide_origin)
        self.assertIsNone(self.session.actual_version)
        self.assertTrue(self.session._version_blocked)
        self.assertIs(self.session.recordings().items, first.recordings.items)
        self.assertEqual(self.session.recordings().state, DataState.READY)

        # A same-build recovery can admit Guide while an independent file read fails.
        self.now += 30
        self.apply(2, ([guide('source-a'), guide('source-b')], []), MetadataError('network_error'))
        self.assertIsNotNone(self.session.guide_origin)
        self.assertIs(self.session.recordings().items, first.recordings.items)
        self.assertEqual(self.session.recordings().updated_at, NOW)
        self.assertTrue(self.session.recordings().stale)

    def test_first_recordings_are_scoped_to_the_verified_build_even_without_guide(self):
        windows = ([guide('source-a'), guide('temporarily-unlisted')], [])
        self.apply(1, windows, page(file_row('old'), total=1))
        self.client.status['version'] = '2026.10.24.0621'
        self.now += 30
        self.apply(2, windows, MetadataError('unsupported', 404))
        recordings = self.session.recordings()
        self.assertEqual((recordings.state, recordings.items, recordings.updated_at),
                         (DataState.UNSUPPORTED, (), None))

    def test_first_incomplete_guide_preserves_a_verified_empty_recordings_result(self):
        files = dict(page(), folders=[{'name': 'Synthetic empty folder'}])
        self.apply(1, ([guide('temporarily-unlisted')], []), files)
        recordings = self.session.recordings()
        self.assertEqual((recordings.state, recordings.items, recordings.updated_at),
                         (DataState.EMPTY, (), NOW))

    def test_partial_refresh_retains_last_known_good_guide_and_recording_age(self):
        first = self.apply(1, ([guide('source-a'), guide('source-b')], []),
                           page(file_row('original'), total=1))
        self.now += 45
        latest = self.apply(2, ([guide('source-a', title='Changed')],
                                [guide('temporary-source')]),
                            MetadataError('http_error', 403))
        self.assertEqual((latest.events.state, latest.recordings.state),
                         (DataState.PARTIAL, DataState.OUTAGE))
        for current, accepted in ((self.session.guide(), first.events),
                                  (self.session.recordings(), first.recordings)):
            self.assertIs(current.items, accepted.items)
            self.assertEqual((current.updated_at, current.age_seconds, current.stale),
                             (NOW, 45, True))
        self.assertIsNone(self.session.guide_origin)


class MetadataRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        guard = patch("socket.socket", side_effect=AssertionError("No network"))
        guard.start()
        self.addCleanup(guard.stop)
        self.client = FakeClient()
        # Static structural conformance, without constructing any real transport.
        self.protocol: MetadataClient = self.client

    def assert_counts(self, counts: tuple[tuple[str, int], ...]) -> None:
        self.assertTrue(all(type(value) is int for _, value in counts))

    def test_empty_scan_is_complete_but_not_snapshot_consistent(self) -> None:
        batch = collect_recordings(self.protocol)
        self.assertEqual((batch.state, batch.items), (DataState.EMPTY, ()))
        self.assertEqual(dict(batch.counts), dict(pages=1, raw_rows=0, unique=0,
                         total=0, complete=1, duplicates=0, conflicts=0, invalid_rows=0))
        self.assertEqual(batch.warnings, ("offset_scan_not_snapshot_consistent",))

    def test_offsets_advance_by_raw_rows_not_deduplicated_rows(self) -> None:
        self.client.pages = [page(file_row("a"), file_row("a"), total=4),
                             page(file_row("b"), file_row("c"), total=4)]
        batch = collect_recordings(self.client, page_size=2)
        self.assertEqual(self.client.calls, [("files", 2, 0), ("files", 2, 2)])
        self.assertEqual([r.id for r in batch.items], ["a", "b", "c"])
        self.assertEqual(batch.state, DataState.PARTIAL)
        self.assertEqual(dict(batch.counts)["raw_rows"], 4)
        self.assertEqual(dict(batch.counts)["complete"], 0)

    def test_repeated_ids_stop_even_at_apparent_terminal_offset(self) -> None:
        self.client.pages = [page(file_row(), total=2), page(file_row(), total=2)]
        batch = collect_recordings(self.client, page_size=1)
        self.assertEqual((batch.state, len(batch.items)), (DataState.PARTIAL, 1))
        self.assertIn("files_no_progress", batch.warnings)
        self.assertEqual(dict(batch.counts)["complete"], 0)

    def test_conflicting_duplicates_are_quarantined_and_partial(self) -> None:
        self.client.pages = [page(file_row(), total=2),
                             page(file_row(title="Different"), total=2)]
        batch = collect_recordings(self.client, page_size=1)
        self.assertEqual(batch.state, DataState.PARTIAL)
        self.assertEqual(batch.items, ())
        self.assertEqual(dict(batch.counts)["conflicts"], 1)
        self.assertIn("conflicting_file", batch.warnings)

    def test_changing_totals_retain_items_without_completeness(self) -> None:
        self.client.pages = [page(file_row("a"), total=3),
                             page(file_row("b"), total=2)]
        batch = collect_recordings(self.client, page_size=1)
        self.assertEqual((batch.state, len(batch.items)), (DataState.PARTIAL, 2))
        self.assertIn("files_total_changed", batch.warnings)
        self.assertEqual((dict(batch.counts)["total"], dict(batch.counts)["complete"]), (3, 0))

    def test_early_empty_is_partial_at_zero_or_later_offset(self) -> None:
        prefixes: tuple[list[object], ...] = ([], [page(file_row(), total=3)])
        for prefix in prefixes:
            with self.subTest(prefix=bool(prefix)):
                client = FakeClient()
                client.pages = prefix + [page(total=3)]
                batch = collect_recordings(client, page_size=1)
                self.assertEqual(batch.state, DataState.PARTIAL)
                self.assertIn("files_early_empty", batch.warnings)
                self.assertEqual(dict(batch.counts)["complete"], 0)

    def test_page_shape_and_raw_limit_checked_before_normalization(self) -> None:
        bad_pages: tuple[object, ...] = (
            [], {}, {"items": [], "total": True}, {"items": [], "total": -1},
            {"items": (), "total": 0}, page(file_row(), file_row(), total=2))
        for bad in bad_pages:
            for prior in (False, True):
                with self.subTest(bad=bad, prior=prior):
                    client = FakeClient()
                    client.pages = ([page(file_row("a"), total=3)] if prior else []) + [bad]
                    with patch("channels_dvr.metadata_repository.dto.files_page",
                               wraps=dto.files_page) as normalize:
                        batch = collect_recordings(client, page_size=1)
                    self.assertEqual(normalize.call_count, int(prior))
                    self.assertEqual(batch.state, DataState.PARTIAL if prior else DataState.MALFORMED)
                    self.assertLessEqual(len(batch.items), 1)
                    self.assert_counts(batch.counts)

    def test_normalizer_schema_failures_and_mismatch_never_complete(self) -> None:
        for payload in (page({"ID": "bad"}, total=1), page(file_row(), total=0)):
            self.client.pages = [payload]
            batch = collect_recordings(self.client)
            self.assertNotIn(batch.state, (DataState.READY, DataState.EMPTY))
            self.assertEqual(dict(batch.counts)["complete"], 0)
        # Explicit normalizer MALFORMED: first failure versus retained prior data.
        for prior in (False, True):
            client = FakeClient()
            client.pages = [page(file_row(), total=2)] if prior else []
            client.pages.append(page(total=2))
            outcomes = ([dto.files_page(page(file_row(), total=2), client.namespace)] if prior else [])
            outcomes += [MetadataBatch((), DataState.MALFORMED, ("invalid_files_shape",))]
            with patch("channels_dvr.metadata_repository.dto.files_page", side_effect=outcomes):
                batch = collect_recordings(client, page_size=1)
            self.assertEqual(batch.state, DataState.PARTIAL if prior else DataState.MALFORMED)

    def test_page_cap_bounds_rows_and_reads(self) -> None:
        self.client.pages = [page(*(file_row(str(i * 100 + j)) for j in range(100)),
                                  total=1001) for i in range(10)]
        batch = collect_recordings(self.client, page_size=100, max_pages=10)
        self.assertEqual((batch.state, len(batch.items)), (DataState.PARTIAL, 1000))
        self.assertEqual(len(self.client.calls), 10)
        self.assertEqual(dict(batch.counts)["raw_rows"], 1000)
        self.assertIn("files_page_limit", batch.warnings)

    def test_transport_error_classification_and_partial_retention(self) -> None:
        cases = {"unsupported": DataState.UNSUPPORTED, "content_type": DataState.MALFORMED,
                 "content_encoding": DataState.MALFORMED, "malformed_json": DataState.MALFORMED,
                 "response_too_large": DataState.MALFORMED, "network_error": DataState.OUTAGE,
                 "http_error": DataState.OUTAGE, "response_timeout": DataState.OUTAGE,
                 "request_budget": DataState.OUTAGE, "secret://private/path": DataState.OUTAGE}
        for code, expected in cases.items():
            for prior in (False, True):
                with self.subTest(code=code, prior=prior):
                    client = FakeClient()
                    error = MetadataError(code)
                    error.args = ("secret://private/path?title=Personal",)
                    client.pages = ([page(file_row(), total=2)] if prior else []) + [error]
                    batch = collect_recordings(client, page_size=1)
                    self.assertEqual(batch.state, DataState.PARTIAL if prior else expected)
                    self.assertNotIn("secret", repr(batch.warnings))
                    self.assertEqual(dict(batch.counts)["complete"], 0)
            client = FakeClient()
            client.jobs = MetadataError(code)
            snapshot = load_metadata(client, time_s=NOW)
            self.assertEqual(snapshot.jobs.state, expected)
            self.assertEqual(snapshot.recordings.state, DataState.EMPTY)

    def test_invalid_limits_rejected_without_reads(self) -> None:
        for value in (True, False, 0, -1, 101, 1.0, "2"):
            with self.subTest(value=value), self.assertRaises(MetadataError):
                collect_recordings(self.client, page_size=value)  # type: ignore[arg-type]
        for value in (True, 0, 17, 2.0):
            with self.assertRaises(MetadataError):
                collect_recordings(self.client, max_pages=value)  # type: ignore[arg-type]
        self.assertEqual(self.client.calls, [])

    def test_identity_failure_propagates_same_exception_before_other_reads(self) -> None:
        error = MetadataError("identity_mismatch")
        self.client.status = error
        with self.assertRaises(MetadataError) as caught:
            load_metadata(self.client, time_s=NOW)
        self.assertIs(caught.exception, error)
        self.assertEqual(self.client.calls, [("status", 0, 0)])

    def test_status_requires_minimal_verified_dictionary(self) -> None:
        statuses: tuple[object, ...] = (
            None, [], {}, {"identity_verified": 1, "version": "v"},
            {"identity_verified": True, "version": 1},
            {"identity_verified": True, "version": ""})
        for status in statuses:
            client = FakeClient()
            client.status = status
            with self.subTest(status=status), self.assertRaises(MetadataError):
                load_metadata(client, time_s=NOW)
            self.assertEqual(client.calls, [("status", 0, 0)])

    def test_empty_snapshot_is_frozen_and_has_requested_horizon(self) -> None:
        for inventory in ([], [channel(hidden=True)]):
            with self.subTest(all_hidden=bool(inventory)):
                client = FakeClient()
                client.channels = inventory
                with patch("channels_dvr.metadata_repository.time.time", return_value=NOW + 10):
                    snapshot = load_metadata(client, time_s=NOW, guide_windows=4)
                self.assertEqual([f.name for f in fields(DevelopmentSnapshot)],
                                 ["namespace", "version", "fetched_at", "horizon", "channels",
                                   "events", "recordings", "jobs", "artwork", "channel_source_ids",
                                   "guide_job_flags", "guide_delivery"])
                art_field = fields(DevelopmentSnapshot)[8]
                self.assertFalse(art_field.compare)
                self.assertFalse(art_field.repr)
                with self.assertRaises(TypeError):
                    DevelopmentSnapshot(snapshot.namespace, snapshot.version, snapshot.fetched_at,
                                        snapshot.horizon, snapshot.channels, snapshot.events,
                                        snapshot.recordings, snapshot.jobs, snapshot.artwork)
                self.assertEqual(snapshot.channel_source_ids, ('source-a',) if inventory else ())
                with self.assertRaises(FrozenInstanceError):
                    setattr(snapshot, "namespace", "other")
                self.assertEqual(snapshot.horizon, (NOW, NOW + 7200))
                self.assertEqual(snapshot.fetched_at, NOW + 10)
                self.assertEqual(snapshot.channels.state, DataState.EMPTY)
                self.assertEqual((snapshot.events.state, snapshot.events.items), (DataState.EMPTY, ()))
                self.assertEqual(snapshot.events.warnings, ("guide_no_visible_channels",))
                self.assertEqual(dict(snapshot.events.counts), dict(
                    requested_windows=4, completed_windows=0, delivered_windows=0, rows=0, events=0,
                    visible_filtered=0, duplicates=0, conflicts=0, lineup_entries=len(inventory),
                    visible_lineup_entries=0, visible_with_rows=0, visible_with_accepted_airings=0,
                    visible_with_suppressed_airings=0))
                self.assertEqual(snapshot.recordings.state, DataState.EMPTY)
                self.assertEqual(snapshot.jobs.state, DataState.EMPTY)
                self.assertEqual([c[0] for c in client.calls], ["status", "channels", "jobs", "files"])
                self.assertIn("guide_no_visible_channels", json.dumps(safe_snapshot_summary(snapshot)))

    def test_populated_snapshot_preserves_unknown_flags(self) -> None:
        self.client.windows = [[guide()]]
        self.client.pages = [page(file_row(), total=1)]
        self.client.jobs = [{"id": "job", "name": "Synthetic", "start_time": NOW,
                             "end_time": NOW + 900}]
        snapshot = load_metadata(self.client, time_s=NOW)
        self.assertTrue(all(b.state == DataState.READY for b in
                            (snapshot.channels, snapshot.events, snapshot.recordings, snapshot.jobs)))
        recording = snapshot.recordings.items[0]
        self.assertEqual((recording.watched_known, recording.resume_known), (False, False))
        self.assertFalse(snapshot.jobs.items[0].padding_known)
        self.assertEqual(snapshot.jobs.items[0].candidates, ())
        self.assertEqual([c[0] for c in self.client.calls],
                         ["status", "channels", "guide", "jobs", "files"])

    def test_four_windows_clip_join_full_keys_dedup_and_first_wins(self) -> None:
        self.client.channels = [channel(), channel("source-b", hidden=True), channel("source-c")]
        rows = [guide(), guide("source-b"), guide("source-c"),
                guide(start=NOW - 900, duration=900), guide(start=NOW + 7200)]
        self.client.windows = [rows, rows, [guide(title="Conflict")], rows]
        snapshot = load_metadata(self.client, time_s=NOW, guide_windows=4)
        batch = snapshot.events
        self.assertEqual(batch.state, DataState.PARTIAL)
        self.assertEqual(len(batch.items), 2)
        self.assertEqual({e.channel.source_id for e in batch.items}, {"source-a", "source-c"})
        self.assertTrue(all(e.title == "Synthetic" for e in batch.items))
        self.assertNotIn("unknown_guide_channel", batch.warnings)
        self.assertIn("conflicting_event", batch.warnings)
        self.assertEqual(dict(batch.counts)["completed_windows"], 3)
        self.assertEqual([c for c in self.client.calls if c[0] == "guide"],
                         [("guide", NOW + i * 1800, 1800) for i in range(4)])
        self.assertEqual(snapshot.horizon, (NOW, NOW + 7200))

    def test_progress_counts_do_not_advance_for_failed_windows_or_pages(self):
        client = self.client
        client.windows = [[guide()], MetadataError('network_error')]
        client.pages = [page(file_row('first'), total=5), page(file_row('second'), total=5),
                        MetadataError('network_error')]
        measurements = []
        snapshot = load_metadata(client, time_s=NOW, guide_windows=4, page_size=1,
                                 progress=lambda *args: measurements.append(args))
        self.assertEqual(measurements, [
            ('live_loading',), ('sync_guide_count', 0, 4), ('sync_guide_count', 1, 4),
            ('sync_recordings',), ('sync_recordings_count', 1), ('sync_recordings_count', 2)])
        self.assertEqual(snapshot.recordings.state, DataState.PARTIAL)
        self.assertEqual(snapshot.events.state, DataState.PARTIAL)

    def test_guide_failure_stops_sequence_and_resources_are_independent(self) -> None:
        for failure, expected in ((MetadataError("unsupported"), DataState.UNSUPPORTED),
                                  (MetadataError("network_error"), DataState.OUTAGE),
                                  (MetadataError("response_too_large"), DataState.OUTAGE),
                                  ({"secret": "private"}, DataState.MALFORMED)):
            for prior in (False, True):
                client = FakeClient()
                client.windows = ([[guide()]] if prior else []) + [failure]
                client.jobs = MetadataError("unsupported")
                snapshot = load_metadata(client, time_s=NOW, guide_windows=4)
                self.assertEqual(snapshot.events.state, DataState.PARTIAL if prior else expected)
                if isinstance(failure, MetadataError) and failure.code == "response_too_large":
                    self.assertIn("guide_response_oversized", snapshot.events.warnings)
                    self.assertNotIn("metadata_malformed", snapshot.events.warnings)
                self.assertEqual(dict(snapshot.events.counts)["completed_windows"], int(prior))
                self.assertEqual(len([c for c in client.calls if c[0] == "guide"]), 1 + int(prior))
                self.assertEqual(snapshot.recordings.state, DataState.EMPTY)
                self.assertEqual(snapshot.jobs.state, DataState.UNSUPPORTED)

    def test_all_unjoined_guide_is_partial_without_qualified_events(self) -> None:
        self.client.windows = [[guide("unknown-source")], [], [], []]
        snapshot = load_metadata(self.client, time_s=NOW, guide_windows=4)
        self.assertEqual((snapshot.events.state, snapshot.events.items), (DataState.PARTIAL, ()))
        self.assertEqual(snapshot.events.warnings, ("unknown_guide_channel",))
        counts = dict(snapshot.events.counts)
        self.assertEqual((counts["rows"], counts["unjoined"], counts["invalid_rows"]), (1, 1, 0))
        self.assertEqual(counts["completed_windows"], 3)
        self.assertEqual([c for c in self.client.calls if c[0] == "guide"],
                         [("guide", NOW + i * 1800, 1800) for i in range(4)])
        self.assertEqual(snapshot.recordings.state, DataState.EMPTY)
        self.assertEqual(snapshot.jobs.state, DataState.EMPTY)
        self.assert_counts(snapshot.events.counts)

    def test_bad_channels_retain_failure_and_skip_guide_without_fabricated_keys(self) -> None:
        payloads: tuple[tuple[object, DataState], ...] = (
            ({}, DataState.MALFORMED), ([{"id": "bad"}], DataState.MALFORMED),
            (MetadataError("network_error"), DataState.OUTAGE),
            (MetadataError("content_type"), DataState.MALFORMED),
            (MetadataError("unsupported"), DataState.UNSUPPORTED))
        for payload, expected in payloads:
            client = FakeClient()
            client.channels = payload
            snapshot = load_metadata(client, time_s=NOW)
            self.assertEqual(snapshot.events.items, ())
            self.assertEqual(snapshot.channels.state, expected)
            self.assertEqual(snapshot.events.state, expected)
            self.assertEqual(snapshot.events.warnings, ("guide_channels_unavailable",))
            self.assertFalse(any(c[0] == "guide" for c in client.calls))
            self.assertEqual(snapshot.recordings.state, DataState.EMPTY)
            self.assertEqual(snapshot.jobs.state, DataState.EMPTY)

    def test_blank_station_airings_display_but_do_not_qualify_for_actions(self) -> None:
        self.client.channels = ([channel(f"mapped-{i}") for i in range(5)]
                                + [channel(f"gap-{i}", station="") for i in range(8)])
        self.client.windows = [[guide(f"mapped-{i}") for i in range(5)]
                               + [guide(f"gap-{i}", station="") for i in range(8)]]
        snapshot = load_metadata(self.client, time_s=NOW)
        self.assertEqual(snapshot.events.state, DataState.READY)
        self.assertEqual(len(snapshot.channels.items), 13)
        self.assertEqual(len(snapshot.events.items), 13)
        self.assertEqual({e.channel.source_id for e in snapshot.events.items if not e.action_qualified},
                         {f"gap-{i}" for i in range(8)})
        self.assertIn("guide_station_missing", snapshot.events.warnings)
        self.assertEqual(dict(snapshot.events.counts)["station_missing_rows"], 8)
        self.assertEqual(dict(snapshot.events.counts)["unqualified_airings"], 8)
        self.assertEqual(dict(snapshot.events.counts)["display_only_events"], 8)
        self.assertEqual(dict(snapshot.events.counts)["visible_with_suppressed_airings"], 0)

    def test_omitted_station_airings_display_across_windows_without_action_qualification(self) -> None:
        inventory = ([channel(f"mapped-{i}") for i in range(5)]
                     + [channel(f"gap-{i}", station=None) for i in range(8)])
        rows: list[object] = []
        for i in range(13):
            source = f"mapped-{i}" if i < 5 else f"gap-{i - 5}"
            # Guide omits Station on all rows: only five public IDs qualify.
            row = guide(source, station=None)
            row["Airings"] = [dict(ProgramID=f"program-{j}", Title="Synthetic",
                                    Time=NOW + j * 900, Duration=7200) for j in range(2)]
            rows.append(row)
        all_channels = dto.public_channels(inventory, self.client.namespace, include_hidden=True)
        # Generic sparse DTO behavior remains available outside this repository.
        generic = dto.guide_window(rows, all_channels.items, self.client.namespace, NOW)
        self.assertEqual((generic.state, len(generic.items)), (DataState.READY, 26))
        for windows in (1, 2):
            with self.subTest(windows=windows):
                client = FakeClient()
                client.channels = inventory
                client.windows = [rows for _ in range(windows)]
                snapshot = load_metadata(client, time_s=NOW, guide_windows=windows)
                self.assertEqual(snapshot.channels.state, DataState.READY)
                self.assertEqual(len(snapshot.channels.items), 13)
                self.assertEqual(sum("Guide station unqualified" in c.groups
                                     for c in snapshot.channels.items), 8)
                self.assertEqual(snapshot.events.state, DataState.READY)
                self.assertEqual(len(snapshot.events.items), 26)
                self.assertEqual({e.channel for e in snapshot.events.items if e.action_qualified},
                                 {c.key for c in snapshot.channels.items
                                  if "Guide station present" in c.groups})
                self.assertEqual(snapshot.events.warnings, ("guide_station_unqualified",))
                counts = dict(snapshot.events.counts)
                for key, value in dict(rows=13, joined_rows=13, airings_seen=26,
                                       accepted=26, station_unqualified_rows=8,
                                       unqualified_airings=16).items():
                    self.assertEqual(counts[key], value * windows)
                self.assertEqual(counts["events"], 26)
                self.assertEqual(counts["display_only_events"], 16)
                self.assertEqual(counts["station_missing_rows"], 0)
                self.assertEqual(counts["completed_windows"], windows)
                self.assertEqual(snapshot.horizon, (NOW, NOW + windows * 1800))
                self.assertEqual([c for c in client.calls if c[0] == "guide"],
                                 [("guide", NOW + i * 1800, 1800) for i in range(windows)])
                summary = json.dumps(safe_snapshot_summary(snapshot))
                self.assertIn('"guide_station_unqualified"', summary)
                self.assertIn(f'"station_unqualified_rows": {8 * windows}', summary)
                self.assertNotIn("mapped-", summary)
                self.assertNotIn("gap-", summary)
                self.assert_counts(snapshot.events.counts)

    def test_station_qualification_disagreement_never_promotes_a_duplicate(self) -> None:
        for first_station in (True, False):
            with self.subTest(first_station=first_station):
                client = FakeClient()
                client.channels = [channel(station=None)]
                qualified = guide()
                unqualified = guide(station=None)
                first, second = (qualified, unqualified) if first_station else (unqualified, qualified)
                client.windows = [[first, second], [first]]
                snapshot = load_metadata(client, time_s=NOW, guide_windows=2)
                self.assertEqual(snapshot.events.state, DataState.READY)
                event, = snapshot.events.items
                self.assertFalse(event.action_qualified)
                self.assertEqual(dict(snapshot.events.counts)["duplicates"], 2)

    def test_summary_excludes_content_ids_origins_and_error_strings(self) -> None:
        self.client.windows = [[guide(title="PRIVATE_TITLE")]]
        self.client.pages = [page(file_row("PRIVATE_ID", title="PRIVATE_TITLE"), total=1)]
        self.client.jobs = MetadataError("network_error")
        snapshot = load_metadata(self.client, time_s=NOW)
        summary = safe_snapshot_summary(snapshot)
        for version in ("2026.08.07.0346", "2026.08.07.0346-pre", "2026.08.07.0346-rc1"):
            with self.subTest(version=version):
                self.assertEqual(safe_snapshot_summary(replace(snapshot, version=version))["version"], version)
        for version in ("unknown", "192.0.2.1", "PRIVATE_TOKEN_abc123", "20.26.08.07",
                        "2026.13.07.0346", "2026.08.07.2460", "2026.08.07.0346-PRIVATE_TOKEN"):
            with self.subTest(version=version):
                redacted = safe_snapshot_summary(replace(snapshot, version=version))
                self.assertEqual(redacted["version"], "unavailable")
                self.assertNotIn(json.dumps(version), json.dumps(redacted))
        encoded = json.dumps(summary)
        for secret in ("PRIVATE_TITLE", "PRIVATE_ID", "source-a", "synthetic", "origin"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(summary["requested_horizon"], (NOW, NOW + 1800))
        poisoned = replace(snapshot, version="https://private/path",
                           channels=MetadataBatch((), DataState.OUTAGE,
                                                  ("https://private/path", "metadata_outage"),
                                                  (("private/path", 1), ("raw_rows", True))))
        safe = safe_snapshot_summary(poisoned)
        self.assertEqual(safe["version"], "unavailable")
        self.assertNotIn("private", json.dumps(safe))
        for batch in (snapshot.channels, snapshot.events, snapshot.recordings, snapshot.jobs):
            self.assert_counts(batch.counts)

    def test_window_arguments_and_maximum_request_budget(self) -> None:
        invalid_args: tuple[dict[str, object], ...] = (
            {"time_s": True}, {"time_s": -1}, {"time_s": 1.0},
            {"time_s": NOW, "guide_windows": True},
            {"time_s": NOW, "guide_windows": 0},
            {"time_s": NOW, "guide_windows": 5})
        for args in invalid_args:
            with self.assertRaises(MetadataError):
                load_metadata(self.client, **args)  # type: ignore[arg-type]
        self.assertEqual(self.client.calls, [])
        self.client.windows = [[] for _ in range(4)]
        self.client.pages = [page(file_row(str(i)), total=10) for i in range(10)]
        snapshot = load_metadata(self.client, time_s=NOW, guide_windows=4,
                                 page_size=1, max_pages=10)
        self.assertEqual(len(self.client.calls), 17)
        self.assertEqual(snapshot.recordings.state, DataState.READY)
        self.assertEqual(dict(snapshot.recordings.counts)["complete"], 1)


if __name__ == "__main__":
    unittest.main()


class GuideJobFlagsTests(unittest.TestCase):
    @staticmethod
    def row(id='job', *, programme='exact-id', start=NOW+1800, numbers=('07.1',),
            skipped=False, failed=False, cancelled=False, completed=False):
        return dict(id=id, name='A title shared with unrelated events',
                    start_time=start, end_time=start+1800, channels=list(numbers),
                    skipped=skipped, failed=failed,
                    item=dict(program_id=programme, cancelled=cancelled, completed=completed))

    @staticmethod
    def snapshot(*rows, duplicate_hidden=False):
        client = FakeClient()
        client.jobs = list(rows)
        if duplicate_hidden:
            client.channels.append(channel('source-b', hidden=True))
        return load_metadata(client, time_s=NOW), client

    def test_exact_record_and_skip_share_existing_read_only_jobs_request(self):
        snap, client = self.snapshot(self.row(), self.row(id='other', start=NOW+3600, skipped=True))
        key = snap.channels.items[0].key
        self.assertEqual(dict(snap.guide_job_flags), {(key, 'exact-id', NOW+1800): 'guide_flag_record',
                                                     (key, 'exact-id', NOW+3600): 'guide_flag_skip'})
        self.assertEqual(sum(c[0] == 'jobs' for c in client.calls), 1)
        self.assertFalse(snap.jobs.items[0].candidates)  # Display evidence only; never action authority.
        with self.assertRaises(TypeError):
            snap.guide_job_flags[key, 'x', NOW] = 'guide_flag_skip'

    def test_missing_ambiguous_failed_and_cancelled_proofs_fail_closed(self):
        tests = ((self.row(numbers=()), {}), (self.row(numbers=('07.1', '07.2')), {}),
                 (self.row(), {'duplicate_hidden': True}), (self.row(skipped=1), {}),
                 (self.row(skipped=True, cancelled=True), {}),
                 (self.row(skipped=True, failed=True), {}),
                 (self.row(completed=True), {}), (self.row(programme=' '), {}))
        for row, kwargs in tests:
            with self.subTest(row=row, kwargs=kwargs):
                self.assertFalse(self.snapshot(row, **kwargs)[0].guide_job_flags)
        for conflicting in (self.row(id='other', skipped=True), self.row(id='other', numbers=('07.1','07.2')),
                            self.row(id='other', numbers=())):
            with self.subTest(conflicting=conflicting):
                self.assertFalse(self.snapshot(self.row(), conflicting)[0].guide_job_flags)

    def test_previous_failed_or_cancelled_job_is_never_positive(self):
        for flags in ({'failed': True}, {'cancelled': True}, {'completed': True}):
            self.assertFalse(self.snapshot(self.row(**flags))[0].guide_job_flags)

    def test_positive_guide_index_proof_and_fresh_jobs_are_both_required(self):
        from channels_dvr.guide_index import IndexInput, build_index
        from channels_dvr.live_loader import LoadResult
        from channels_dvr.live_session import LiveDataSession

        client = FakeClient()
        client.jobs = [self.row()]
        client.windows = [[guide()]]
        snapshot = replace(load_metadata(client, time_s=NOW), fetched_at=NOW)
        now = [NOW]
        session = LiveDataSession(snapshot.namespace, snapshot.version, clock=lambda: now[0])
        ticket = object()
        session.begin(1, NOW, 1, index_ticket=ticket)
        self.assertTrue(session.apply(LoadResult(1, NOW, 1, snapshot, None)))
        origin = session.guide_origin
        self.assertIsNotNone(origin)
        source = IndexInput(origin.events, origin.channels, origin.namespace, origin.version,
                            origin.horizon, origin.fetched_at, 1, ticket, origin.owner, 1,
                            delivery=origin.delivery)
        product = build_index(source)
        self.assertEqual(session.guide_job_flags(product), snapshot.guide_job_flags)
        self.assertTrue(session.guide_job_flags(product))
        self.assertFalse(session.guide_job_flags(build_index(replace(source, ticket=object()))))
        self.assertFalse(session.guide_job_flags(build_index(replace(source, delivery=()))))
        now[0] += 301
        self.assertFalse(session.guide_job_flags(product))
        session.begin(2, NOW, 1)
        self.assertFalse(session.guide_job_flags(product))


class GuideChannelQuarantineTests(unittest.TestCase):
    def client_with_conflict(self, hidden=False):
        client = FakeClient()
        bad = channel('private-conflict', hidden=hidden)
        bad['logo_url'] = 'https://example.invalid/private-logo'
        bad['source_name'] = 'Quarantined label'
        clean = dict(channel('selected'), source_name='Trusted source')
        client.channels = [bad, clean, dict(bad, station_id='other-station'), dict(clean), dict(bad)]
        client.windows = [[guide('private-conflict'), guide('selected')]] * 4
        return client

    def test_visible_and_hidden_conflicts_are_quarantined_in_live_guide(self):
        from channels_dvr.live_loader import _read_details
        for hidden in (False, True):
            client = self.client_with_conflict(hidden)
            result = load_metadata(client, time_s=NOW, guide_windows=4)
            self.assertEqual(result.channels.state, DataState.READY)
            self.assertEqual(result.events.state, DataState.READY)
            self.assertEqual([ch.key.source_id for ch in result.channels.items], ['selected'])
            self.assertEqual([e.channel.source_id for e in result.events.items], ['selected'])
            self.assertEqual(result.channel_source_ids, ('selected',))
            self.assertEqual(dict(result.channels.counts)['quarantined_channels'], 1)
            self.assertEqual(dict(result.events.counts)['completed_windows'], 4)
            self.assertEqual(dict(result.events.counts)['quarantined_guide_rows'], 4)
            self.assertNotIn('unknown_guide_channel', result.events.warnings)
            self.assertFalse(result.artwork.references)
            detail = _read_details(result, client, None)
            self.assertIn('guide_channels_quarantined', detail)
            self.assertIn('quarantined_channels=1', detail)
            report = detail + json.dumps(safe_snapshot_summary(result))
            self.assertNotIn('private-conflict', report)
            self.assertNotIn('private-logo', report)
            self.assertNotIn('Quarantined label', report)
            session = LiveDataSession(client.namespace, client.status['version'],
                                      clock=lambda: result.fetched_at)
            session.begin(1, NOW, 4)
            self.assertTrue(session.apply(LoadResult(1, NOW, 4, result, None)))
            self.assertIsNotNone(session.guide_origin)
            self.assertTrue(session.guide().can_browse)
            self.assertIn('Conflicting channels were left out', session.warning_details())

    def test_one_join_snapshot_spans_all_four_verified_windows(self):
        client = self.client_with_conflict()
        for window, rows in enumerate(client.windows):
            client.windows[window] = [guide('selected', start=NOW + 1800 * window),
                                      guide('private-conflict', start=NOW + 1800 * window)]
        with patch.object(dto.GuideChannelLookup, 'from_channels',
                          wraps=dto.GuideChannelLookup.from_channels) as join:
            result = load_metadata(client, time_s=NOW, guide_windows=4)
        self.assertEqual(join.call_count, 1)
        self.assertEqual(dict(result.events.counts)['completed_windows'], 4)
        self.assertEqual(dict(result.events.counts)['quarantined_guide_rows'], 4)
        self.assertEqual([ev.start for ev in result.events.items],
                         [NOW + 1800 * window for window in range(4)])
        self.assertTrue(all(ev.channel.source_id == 'selected' for ev in result.events.items))

    def test_only_ambiguous_replaces_previous_lineup_without_an_action_target(self):
        client = FakeClient()
        client.windows = [[guide()]]
        first = load_metadata(client, time_s=NOW)
        session = LiveDataSession(client.namespace, client.status['version'], clock=lambda: first.fetched_at)
        session.begin(1, NOW, 1)
        self.assertTrue(session.apply(LoadResult(1, NOW, 1, first, None)))
        self.assertTrue(session.guide().can_browse)
        client.pages = [page()]
        client.channels = [channel(), dict(channel(), name='Conflicting')]
        result = load_metadata(client, time_s=NOW)
        session.begin(2, NOW, 1)
        self.assertTrue(session.apply(LoadResult(2, NOW, 1, result, None)))
        self.assertEqual((session.guide().state, session.guide().items), (DataState.EMPTY, ()))
        self.assertEqual(session.repository.channels, ())
        self.assertFalse(session.guide().can_browse)
        self.assertIn('guide_channels_quarantined', result.events.warnings)
        self.assertEqual(sum(op[0] == 'guide' for op in client.calls), 1)

    def test_unknown_nonquarantined_rows_still_reject_refresh(self):
        client = self.client_with_conflict()
        client.windows = [[guide('selected'), guide('private-conflict'), guide('not-known')], [], [], []]
        result = load_metadata(client, time_s=NOW, guide_windows=4)
        self.assertEqual(result.events.state, DataState.PARTIAL)
        self.assertIn('unknown_guide_channel', result.events.warnings)
        self.assertEqual(dict(result.events.counts)['completed_windows'], 3)
        self.assertEqual(sum(row[0] == 'guide' for row in client.calls), 4)

    def test_full_key_scope_and_report_sized_fixture(self):
        client = FakeClient()
        client.channels = [dict(channel('synthetic'), id=f'fixture-{i}', number=str(i)) for i in range(7769)]
        client.channels.extend(dict(row, station_id='conflict') for row in client.channels[7754:])
        client.windows = []
        for window, count in enumerate((4522, 4522, 4522, 4521)):
            rows = []
            # Repeating rows across windows must not inflate distinct delivery coverage.
            for row in client.channels[:count] + client.channels[7754:7769]:
                value = guide('synthetic', start=NOW + 1800 * window, duration=1800)
                value['Channel']['ChannelID'] = row['id']
                rows.append(value)
            client.windows.append(rows)
        result = load_metadata(client, time_s=NOW, guide_windows=4)
        self.assertEqual(len(result.channels.items), 7754)
        self.assertEqual(dict(result.channels.counts)['quarantined_channels'], 15)
        counts = dict(result.events.counts)
        self.assertEqual((counts['completed_windows'], counts['delivered_windows']), (4, 4))
        self.assertEqual([counts[f'window_{i}_rows'] for i in range(1, 5)], [4537, 4537, 4537, 4536])
        self.assertEqual(counts['quarantined_guide_rows'], 60)
        self.assertEqual(counts['visible_with_rows'], 4522)
        self.assertEqual(counts['visible_with_accepted_airings'], 4522)
        self.assertEqual(counts['visible_with_suppressed_airings'], 0)
        self.assertEqual(len(result.events.items), 18087)

    def test_coverage_separates_missing_empty_suppressed_and_accepted_rows(self):
        from channels_dvr.live_loader import _read_details
        client = FakeClient()
        client.channels = [channel('ready-private'), channel('empty-private'), channel('absent-private'),
                           channel('suppressed-private', station=''), channel('hidden-private', hidden=True),
                           channel('display-private', station=None)]
        usable = guide('ready-private')
        suppressed = guide('suppressed-private', station='')
        good = suppressed['Airings'][0]
        suppressed['Airings'] = [
            {key: value for key, value in good.items() if key != 'ProgramID'},
            dict(good, Time='invalid'), dict(good, Duration=0), dict(good, Duration=None),
            dict(good, Title=' '), dict(good, ProgramID=[]),
        ]
        client.windows = [[usable, usable, dict(guide('empty-private'), Airings=[]), suppressed,
                           guide('hidden-private', station=''), guide('display-private', station=None)],
                          [], [usable], []]
        result = load_metadata(client, time_s=NOW, guide_windows=4)
        self.assertEqual(result.events.state, DataState.PARTIAL)
        counts = dict(result.events.counts)
        self.assertEqual((counts['lineup_entries'], counts['visible_lineup_entries']), (6, 5))
        self.assertEqual([counts[f'window_{i}_rows'] for i in range(1, 5)], [6, 0, 1, 0])
        self.assertEqual([counts[f'window_{i}_visible_with_rows'] for i in range(1, 5)], [4, 0, 1, 0])
        self.assertEqual((counts['visible_with_rows'], counts['visible_with_accepted_airings'],
                          counts['visible_with_suppressed_airings'], counts['visible_without_rows']),
                         (4, 2, 1, 1))
        self.assertEqual(counts['missing_program_id'], 1)
        self.assertEqual({event.channel.source_id for event in result.events.items},
                         {'ready-private', 'display-private'})
        self.assertEqual({event.id for event in result.events.items}, {'program'})
        details = _read_details(result, client, None)
        self.assertIn('window_2_rows=0', details)
        self.assertIn('window_1_airing_program_id=2', details)
        self.assertIn('window_1_airing_time=1', details)
        self.assertIn('visible_with_rows=4', details)
        self.assertIn('visible_without_rows=1', details)
        self.assertIn('unqualified_airings=8', details)
        self.assertIn('display_only_events=1', details)
        self.assertNotIn('-private', details + json.dumps(safe_snapshot_summary(result)))

    def test_coverage_distinguishes_empty_delivered_window_from_failed_request(self):
        client = FakeClient()
        client.windows = [[], MetadataError('response_too_large')]
        result = load_metadata(client, time_s=NOW, guide_windows=4)
        counts = dict(result.events.counts)
        self.assertEqual(result.events.state, DataState.OUTAGE)
        self.assertEqual((counts['completed_windows'], counts['delivered_windows']), (1, 1))
        self.assertEqual(counts['window_1_rows'], 0)
        self.assertNotIn('window_2_rows', counts)
        self.assertEqual(counts['visible_with_rows'], 0)

    def test_default_action_catalog_and_fresh_live_lookup_remain_strict(self):
        from channels_dvr.models import ChannelKey
        from channels_dvr.playback_descriptors import live_label, live_url
        from channels_dvr.playback_descriptors import PlaybackError
        client = self.client_with_conflict()
        self.assertEqual(dto.public_channels(client.channels, client.namespace).state, DataState.PARTIAL)
        key = ChannelKey(client.namespace, 'private-conflict', '001')
        with self.assertRaises(PlaybackError):
            live_url('http://192.0.2.1:8089', key, client.channels, [], '')
        with self.assertRaises(PlaybackError):
            live_label(key, client.channels)
