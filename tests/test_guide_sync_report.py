"""Offline Guide sync diagnostics through the bounded HTTP and cache paths."""
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

from channels_dvr.guide_disk_cache import BLOCK, GuideDiskCache, cache_scope, guide_days
from channels_dvr.guide_fill_store import CADENCE, SlotFillStore
from channels_dvr.guide_limits import DAY_SECONDS, DEFAULT_RESPONSE_PRESET, MIB, RESPONSE_LIMITS, SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_sync_report import GuideAttempt, GuideSyncHistory
from channels_dvr.live_loader import DevelopmentConfig, _default_client
from channels_dvr.metadata_http import ChannelsMetadataClient, MetadataError
from channels_dvr.metadata_models import public_channels
from test_metadata_http import FakeClock, FakeOpener, FakeResponse, status_response


SMALL_VISIBLE = 250
VERSION = '2026.10.24.0621'
START = 1_800_000_000 // BLOCK * BLOCK
CONFIG = DevelopmentConfig.from_address('192.0.2.10')


def compact_json(value):
    return json.dumps(value, separators=(',', ':')).encode('utf-8')


class SmallGuideOpener:
    """A mixed-source lineup with regular, long and absent listings."""

    def __init__(self, clock):
        self.clock = clock
        self.mode = 'clean'
        self.requests = []
        self.bodies = []
        self.lineup = [dict(id=f'private-channel-{i}', source_id=f'private-source-{i % 4}',
                            number=str(i + 1), name=f'Private channel {i + 1}',
                            station_id=f'private-station-{i}', hidden=i >= SMALL_VISIBLE)
                       for i in range(SMALL_VISIBLE + 2)]
        self.channel_body = compact_json(self.lineup)

    def rows(self, start):
        reply = []
        for index, channel in enumerate(self.lineup[:SMALL_VISIBLE]):
            airings = []
            if index % 17 or index == 0:
                length = 2 * SLOT if index % 7 == 6 else SLOT
                begin = start - start % length
                airings.append(dict(ProgramID=f'private-program-{index}-{begin}',
                                    Title=f'Private listing {index + 1}', Time=begin, Duration=length,
                                    Summary='Synthetic schedule synopsis for the Guide replay.'))
            reply.append(dict(Channel={'DeviceID': channel['source_id'], 'ChannelID': channel['id'],
                                       'Station': channel['station_id']}, Airings=airings))
        if self.mode == 'damaged':
            reply[-1]['Airings'] = {'invalid': 'private-malformed-value'}
        return reply

    def open(self, request, *, timeout):
        target = urlsplit(request.full_url)
        if request.get_method() != 'GET' or timeout != 5:
            raise AssertionError('Unexpected method or timeout')
        if target.path == '/status':
            return status_response(VERSION)
        if target.path == '/api/v1/channels':
            return FakeResponse(self.channel_body)
        if target.path == '/api/v1/jobs':
            return FakeResponse()
        if target.path == '/dvr/files':
            return FakeResponse(b'{"items":[],"total":0}')
        if target.path != '/devices/ANY/guide':
            raise AssertionError('Unexpected read')
        query = parse_qs(target.query)
        if query.get('duration') != [str(SLOT)] or query.get('raw') != ['false']:
            raise AssertionError('Unexpected Guide window')
        start = int(query['time'][0])
        body = compact_json(self.rows(start))
        self.requests.append(start)
        self.bodies.append(len(body))
        delay = {'damaged': 2, 'delayed': 6}.get(self.mode, 0)
        clock = self.clock

        class Response(FakeResponse):
            def read1(self, amt):
                if not self.read_sizes:
                    clock.advance(delay)
                return super().read1(amt)

        response = Response(body)
        response.headers['Content-Length'] = str(len(body))
        return response


class GuideSyncReportTests(unittest.TestCase):
    def test_transport_measures_body_bytes_and_distinguishes_timeout_phases(self):
        clock = FakeClock()
        body = b'[]'

        class TimedBody(FakeResponse):
            def read1(self, amount):
                clock.advance(.125)
                return super().read1(amount)

        class TimedOutBody(FakeResponse):
            def read1(self, amount):
                raise socket.timeout('private body failure')

        rejected = FakeResponse(body)
        rejected.headers['Content-Length'] = str(12 * MIB + 1)
        opener = FakeOpener(status_response(VERSION), TimedBody(body), TimedOutBody(body),
                            URLError(socket.timeout('private open failure')), rejected, TimedBody(body))
        client = ChannelsMetadataClient(CONFIG.origin, namespace=CONFIG.namespace, expected_version=VERSION,
                                        guide_max_bytes=12 * MIB, request_budget=6, opener=opener)
        history = GuideSyncHistory()
        expected = ['Listings received', 'Response body read timed out',
                    'Request timed out before reading the body', 'Oversized response',
                    'Request deadline exceeded by the end of JSON decode', 'Skipped before request — client request limit']
        decode_time = .5

        def decode(value, **kwargs):
            clock.advance(decode_time)
            return json.loads(value, **kwargs)

        with patch('channels_dvr.metadata_http.time', SimpleNamespace(monotonic=clock.monotonic)):
            client.verify_status()
            with patch('channels_dvr.metadata_http.json', SimpleNamespace(loads=decode)):
                attempts = []
                for index, label in enumerate(expected):
                    attempt = GuideAttempt()
                    attempts.append(attempt)
                    if index == 4:
                        decode_time = 5
                    try:
                        self.assertEqual(attempt.read(client, START, SLOT), [])
                    except MetadataError as error:
                        attempt.failed_read(error)
                    else:
                        attempt.result = label
                    self.assertIn(label, attempt.lines('Window')[0])
        self.assertEqual(len(opener.calls), 6)
        self.assertFalse(rejected.read_sizes)
        self.assertIsNone(attempts[3].request.body_bytes)
        self.assertIsNone(attempts[5].request)
        history.foreground(attempts[:4])
        report = history.text()
        for part in ('request elapsed 750 ms', 'body read 250 ms', 'UTF-8 and JSON decode 500 ms',
                     'body bytes read 2', 'body bytes read 0 (incomplete body)'):
            self.assertIn(part, report)
        for secret in ('private', CONFIG.origin, '/devices/ANY/guide', str(12 * MIB + 1)):
            self.assertNotIn(secret, report)

    def test_small_slot_fill_reports_pending_retry_recovery_and_cache_write_failure(self):
        with TemporaryDirectory() as profile:
            # Leave one six-hour block for the worker to acquire normally.
            cache = GuideDiskCache(profile, 2, storage_mode='128')
            clock = FakeClock()
            opener = SmallGuideOpener(clock)
            lineup = public_channels(opener.lineup, CONFIG.namespace).items
            keys = frozenset(channel.key for channel in lineup)
            self.assertEqual(len(keys), SMALL_VISIBLE)
            scope = cache_scope(CONFIG, {'identity_verified': True, 'version': VERSION}, keys)
            for start in range(START + BLOCK, START + 2 * DAY_SECONDS, BLOCK):
                cache.publish_block(scope, start, (), START)
            history = GuideSyncHistory()

            def advance(tick, mode):
                opener.mode = mode
                client = _default_client(CONFIG)
                return fill_next(cache, CONFIG, (VERSION, keys), client, START + tick,
                                 0, DEFAULT_RESPONSE_PRESET, 'fixture', lambda: None, report=history.idle)

            with patch('channels_dvr.metadata_http.build_opener', return_value=opener), \
                    patch('channels_dvr.metadata_http.time', SimpleNamespace(monotonic=clock.monotonic)):
                slot, progress, _ = advance(0, 'damaged')
                self.assertEqual(slot, START)
                self.assertEqual((progress.pending, progress.failed), (1, 0))
                self.assertIsNone(cache.page(scope, START, START + SLOT, START, complete_slot=True))
                partial = cache.page(scope, START, START + SLOT, START, fill_slots=True)
                self.assertGreater(len(partial), 200)
                self.assertIn('Initial slot attempt — Data rejected', history.text())
                self.assertIn('invalid rows 1', history.text())
                self.assertIn('Pending retry', history.text())
                slot, progress, _ = advance(CADENCE, 'delayed')
                self.assertEqual(slot, START + SLOT)
                self.assertEqual(progress.pending, 2)
                self.assertIsNone(cache.page(scope, slot, slot + SLOT, START + CADENCE, complete_slot=True))
                self.assertIn('Response body read timed out', history.text())
                self.assertIn('body read 6000 ms', history.text())
                self.assertIn('(incomplete body)', history.text())
                for step in range(2, BLOCK // SLOT):
                    advance(step * CADENCE, 'clean')
                retry_at = (BLOCK // SLOT) * CADENCE
                slot, progress, _ = advance(retry_at, 'damaged')
                self.assertEqual(slot, START)
                self.assertEqual(progress.pending, 2)
                self.assertIn('Repair retry — Data rejected', history.text())
                self.assertIn('previous saved slot retained', history.text())
                self.assertEqual(cache.page(scope, START, START+SLOT, START+retry_at, fill_slots=True), partial)
                slot, progress, _ = advance(retry_at + CADENCE, 'clean')
                self.assertEqual((slot, progress.pending), (START + SLOT, 1))
                self.assertIn('Repair retry — Listings received', history.text())
                self.assertIn('Retry succeeded', history.text())
                self.assertGreater(len(cache.page(scope, slot, slot+SLOT, START+retry_at+CADENCE,
                                                  complete_slot=True)), 200)
                # Refresh a covered slot and fail inside the transaction.
                opener.mode = 'clean'
                with patch.object(cache, 'store_rows', side_effect=OSError('private path')):
                    with self.assertRaises(OSError):
                        fill_next(cache, CONFIG, (VERSION, keys), _default_client(CONFIG), START+retry_at+2*CADENCE,
                                  1, DEFAULT_RESPONSE_PRESET, 'fixture', lambda: None, report=history.idle)
            report = history.text()
            self.assertIn('cache write failed', report)
            self.assertNotIn('private', report)
            after_failure = START + retry_at + 2 * CADENCE
            self.assertEqual(SlotFillStore(cache, scope, 'fixture', 'standard').progress(after_failure).pending, 1)
            self.assertGreater(len(cache.page(scope, slot, slot+SLOT, after_failure, complete_slot=True)), 200)

    def test_history_bounds_and_only_explicit_export_survives_a_new_session(self):
        history = GuideSyncHistory()
        for index in range(20):
            attempt = GuideAttempt()
            attempt.result = 'Listings received'
            history.foreground([attempt])
            history.idle(attempt, index % 3)
        report = history.text()
        self.assertEqual(report.count('Window 1'), 4)
        self.assertEqual(report.count('Listings received'), 16)
        self.assertEqual(guide_days(''), 3)
        self.assertEqual(RESPONSE_LIMITS[DEFAULT_RESPONSE_PRESET], 12 * MIB)
        with TemporaryDirectory() as profile:
            self.assertEqual(list(Path(profile).iterdir()), [])
            destination = history.export(profile)
            self.assertEqual(destination.read_text(encoding='utf-8'), report + '\n')
            self.assertIn('No foreground', GuideSyncHistory().text())
            self.assertEqual(list(Path(profile).iterdir()), [destination])
