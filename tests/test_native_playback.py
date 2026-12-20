"""New playback contracts under fake metadata only; no old fixture/guard rebases."""
from collections import defaultdict
from dataclasses import replace
from email.message import Message
import io
import json
from pathlib import Path
from socket import timeout as SocketTimeout
from tempfile import TemporaryDirectory
from threading import Event, get_ident
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from guide_parity_fixture import SOURCE_A, SOURCE_B
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.metadata_http import MetadataError, _NoRedirect
from channels_dvr.models import ChannelKey, Recording
from channels_dvr.library import LibraryBrowser
from channels_dvr.playback_descriptors import (PlaybackError, PlaybackSelection,
    PlaybackDescriptor, LibraryRecording, component, media_url, recording_url, live_url,
    LIVE_PLAYLIST_BYTES, m3u)
from channels_dvr.playback_http import PlaybackMetadataClient
from channels_dvr.playback_worker import PlaybackWorker
from channels_dvr import recording_files

ORIGIN = 'http://192.0.2.10:8089'
CONFIG = DevelopmentConfig(ORIGIN)
NS = CONFIG.namespace
KEY = ChannelKey(NS, 'device', '28.1')
PUBLIC = [dict(id='28.1', source_id='device', number='28.1')]
DEVICES = [dict(DeviceID='device', TunerCount=4, Channels=[dict(GuideNumber='28.1', GuideName='PBS')])]
MEDIA = ORIGIN + '/devices/ANY/channels/28.1/stream.mpg?codec=copy&format=ts'
PLAYLIST = ('#EXTM3U\n#EXTINF:-1 channel-id="28.1" tvg-chno="28.1" tvg-id="external-guide-id",PBS\n' + MEDIA + '\n').encode()
FILE = dict(ID='file-A', Completed=True, Processed=True, Duration=148.271466, Airing=dict(ProgramID='p'))
EPISODES = [dict(id='file-A', program_id='p')]


def record(**changes):
    return replace(Recording('file-A', 'Episode', 'Show', 1, 1, False, 100, None,
        namespace=NS, provenance='unknown'), **changes)


def selection(kind='recording'):
    return PlaybackSelection(kind, LibraryRecording.selected(record()) if kind == 'recording' else KEY, 1, 'Title')


def large_live_fixture(origin):
    channels = []
    inventories = defaultdict(list)
    playlist = ['#EXTM3U']
    for index in range(7769):
        source = f'M3U-Synthetic-{index // 2200}'
        number = '65.2' if index == 0 else str(index + 1000)
        identity = f'fixture-{index:05d}'
        station = f'guide-station-{index:05d}'
        name = f'Fixture station {index:05d}'
        image = f'{origin}/images/{station}/logo/transparent/television-station.png'
        channel = dict(id=identity, source_id=source, number=number, name=name, station_id=station,
                       logo_url=image, source_name='Synthetic Cable and Streaming', hidden=False, favorited=False)
        channels.append(channel)
        if 0 < index <= 15:
            channels.append(dict(channel, number=str(index + 12000)))
        inventories[source].append(dict(ID=identity, GuideNumber=number, GuideName=name, Station=station,
            Image=image, HD=True, Favorite=False, Hidden=False, DRM=False, Tags=['HD', 'TV'],
            VideoCodec='H264', AudioCodec='AAC', ChannelMatch='exact', Gracenote=True,
            Source='fixture', HasGuide=True))
        playlist.append(f'#EXTINF:-1 channel-id="{identity}" tvg-chno="{number}" tvg-id="{station}" '
                        f'tvg-name="{name}" tvg-logo="{image}" group-title="Synthetic Cable & Streaming HD",{name}')
        playlist.append(f'{origin}/devices/ANY/channels/{identity}/stream.mpg?format=ts&codec=copy')
    devices = [dict(DeviceID=source, FriendlyName='Synthetic Cable and Streaming', Channels=rows)
               for source, rows in inventories.items()]
    return channels, devices, ('\n'.join(playlist)+'\n').encode()


class Descriptors(unittest.TestCase):
    def test_recording_fractional_duration_absent_source_and_optional_flags(self):
        self.assertEqual(recording_url(ORIGIN, selection().identity, FILE, EPISODES),
                         ORIGIN + '/dvr/files/file-A/hls')
        self.assertEqual(recording_url(ORIGIN, selection().identity, dict(FILE, Path='C:/not/media'), EPISODES),
                         ORIGIN + '/dvr/files/file-A/hls')

    def test_recording_rejects_each_contraindication_without_inventing_false(self):
        for name, bad in [('Completed', False), ('Processed', False), ('Completed', 1),
            ('Recording', True), ('Corrupt', True), ('Failed', True), ('Deleted', True),
            ('Corrupt', None), ('Duration', 0), ('Duration', -1), ('Duration', True),
            ('Duration', float('nan')), ('Duration', float('inf')), ('ID', 'other'), ('ID', 1)]:
            with self.subTest(field=name, value=bad), self.assertRaises(PlaybackError):
                recording_url(ORIGIN, selection().identity, dict(FILE, **{name: bad}), EPISODES)

    def test_public_recordings_context_exact_id_source_and_program_consistency(self):
        for public in ([], EPISODES * 2, [dict(id='other')], [dict(id='file-A', source='imports')],
                       [dict(id='file-A', program_id='other')], [dict(id=1)], {}):
            with self.subTest(public=public), self.assertRaises(PlaybackError):
                recording_url(ORIGIN, selection().identity, FILE, public)
        recording_url(ORIGIN, selection().identity, FILE, [dict(id='file-A', source='recordings')])

    def test_opaque_ids_no_numeric_conversion_strip_or_dot_segments(self):
        self.assertEqual(component('0001'), '0001')
        self.assertEqual(component('épisode A'), '%C3%A9pisode%20A')
        for value in (1, '', ' ', '.', '..', '../one', 'x%2Fy', 'x?y', 'a#b', 'a|Header=x', 'x\\y', 'x\x7f', '\ud800'):
            with self.subTest(value=repr(value)), self.assertRaises(PlaybackError):
                component(value)

    def test_basic_same_origin_and_path_policy(self):
        self.assertEqual(media_url(ORIGIN, '/dvr/files/a/hls'), ORIGIN+'/dvr/files/a/hls')
        for value in ('file:///one', 'http://other/a', '//other/a', ORIGIN+'/a/../b',
            ORIGIN+'/a/%2e%2e/b', ORIGIN+'/a/%252e/b', ORIGIN+'/a%2Fb', ORIGIN+'/a#x',
            ORIGIN+'/a|User-Agent=x', ORIGIN+'/a?q=%0a', ORIGIN+'/a?q=%7c', 'http://u:p@192.0.2.10:8089/a'):
            with self.subTest(value=value), self.assertRaises(PlaybackError):
                media_url(ORIGIN, value)

    def test_live_documented_guidenumber_fallback_and_external_guide_id(self):
        self.assertEqual(live_url(ORIGIN, KEY, PUBLIC, DEVICES, PLAYLIST), (MEDIA, False))
        explicit = [dict(DeviceID='device', Channels=[dict(ID='28.1')])]
        pinned = PLAYLIST.replace(b'/devices/ANY/', b'/devices/device/')
        self.assertTrue(live_url(ORIGIN, KEY, PUBLIC, explicit, pinned)[1])

    def test_live_fallback_refuses_ambiguity_and_explicit_id_contradiction(self):
        bads = [([dict(PUBLIC[0], id='different')], DEVICES),
                (PUBLIC, [dict(DeviceID='device', Channels=DEVICES[0]['Channels']*2)]),
                (PUBLIC, [dict(DeviceID='device', Channels=[dict(ID='wrong', GuideNumber='28.1')])]),
                (PUBLIC, [dict(DeviceID='other', Channels=DEVICES[0]['Channels'])]),
                (PUBLIC+[dict(PUBLIC[0], source_id='other')], DEVICES)]
        for channels, devices in bads:
            with self.subTest(channels=channels, devices=devices), self.assertRaises(PlaybackError):
                live_url(ORIGIN, KEY, channels, devices, PLAYLIST)

    def test_any_requires_full_catalog_unique_backend_id_even_with_explicit_source_id(self):
        channels = PUBLIC + [dict(id='28.1', source_id='other', number='99')]
        devices = [dict(DeviceID='device', Channels=[dict(ID='28.1')])]
        with self.assertRaises(PlaybackError):
            live_url(ORIGIN, KEY, channels, devices, PLAYLIST)
        self.assertTrue(live_url(ORIGIN, KEY, channels, devices, PLAYLIST.replace(b'/ANY/', b'/device/'))[1])

    def test_live_requires_actual_uri_identity_not_just_attributes(self):
        for wire in (PLAYLIST.replace(b'channels/28.1/', b'channels/99/'),
            PLAYLIST.replace(b'channel-id="28.1"', b'channel-id="99"'),
            PLAYLIST.replace(b'tvg-chno="28.1"', b'tvg-chno="99"'),
            PLAYLIST + PLAYLIST.split(b'\n', 1)[1],
            PLAYLIST.replace(b'192.0.2.10', b'192.0.2.11'),
            PLAYLIST.replace(b'/ANY/', b'/other/')):
            with self.subTest(wire=wire), self.assertRaises(PlaybackError):
                live_url(ORIGIN, KEY, PUBLIC, DEVICES, wire)

    def test_custom_number_route_requires_both_exact_identifiers(self):
        key = ChannelKey(NS, 'M3U-custom', 'internal-cooking')
        channel = dict(id=key.channel_id, source_id=key.source_id, number='716')
        public = [channel]
        device = dict(DeviceID=key.source_id, Channels=[dict(ID=key.channel_id, GuideNumber='716')])
        devices = [device]
        url = ORIGIN+'/devices/ANY/channels/716/stream.mpg'
        playlist = ('#EXTM3U\n#EXTINF:-1 channel-id="716" tvg-chno="716",Cooking\n'+url+'\n').encode()
        self.assertEqual(live_url(ORIGIN, key, public, devices, playlist), (url, False))
        pinned = playlist.replace(b'/ANY/', b'/M3U-custom/')
        self.assertTrue(live_url(ORIGIN, key, public, devices, pinned)[1])
        for parts in (
            (public, devices, playlist.replace(b' channel-id="716"', b'')),
            (public, devices, playlist.replace(b'tvg-chno="716"', b'tvg-chno="761"')),
            (public, devices, playlist.replace(b'/716/', b'/761/')),
            (public, [dict(device, Channels=[dict(GuideNumber='716')])], playlist),
            (public+[dict(channel, id='other', source_id='second')], devices, playlist),
            (public+[dict(channel, id='716', number='900', source_id='second')], devices, playlist),
            (public, devices+[dict(DeviceID='second', Channels=[dict(ID='different', GuideNumber='716')])], playlist),
            (public, [dict(device, Channels=device['Channels']+[dict(ID='716', GuideNumber='718')])], pinned),
            (public, devices, playlist+playlist.split(b'\n',1)[1]),
            (public, devices, playlist+playlist.split(b'\n',1)[1].replace(b'channel-id="716"', b'channel-id="761"')),
        ):
            with self.subTest(evidence=parts), self.assertRaises(PlaybackError):
                live_url(ORIGIN, key, *parts)

    def test_ambiguous_generic_number_does_not_poison_exact_scoped_route(self):
        key = ChannelKey(NS, 'M3U-custom', 'internal-cooking')
        other = 'another'
        public = [dict(id=key.channel_id, source_id=key.source_id, number='716'),
                  dict(id='other-id', source_id=other, number='716')]
        devices = [dict(DeviceID=key.source_id, Channels=[dict(ID=key.channel_id, GuideNumber='716')]),
                   dict(DeviceID=other, Channels=[dict(ID='other-id', GuideNumber='716')])]
        scoped = ORIGIN+'/devices/M3U-custom/channels/internal-cooking/stream.mpg'
        unscoped = ORIGIN+'/devices/ANY/channels/716/stream.mpg'
        exact_line = f'#EXTINF:-1 channel-id="internal-cooking" tvg-chno="716",Exact\n{scoped}\n'
        alias_line = f'#EXTINF:-1 channel-id="716" tvg-chno="716",Alias\n{unscoped}\n'
        for lines in (alias_line+exact_line, exact_line+alias_line):
            self.assertEqual(live_url(ORIGIN, key, public, devices, ('#EXTM3U\n'+lines).encode()),
                             (scoped, True))
        with self.assertRaises(PlaybackError):
            live_url(ORIGIN, key, public, devices, ('#EXTM3U\n'+alias_line).encode())

    def test_playlist_bounds_bad_attributes_and_player_directives(self):
        for wire in (b'not m3u', b'#EXTM3U\n#EXTINF:-1,Missing\n',
            PLAYLIST.replace(b'channel-id="28.1"', b'channel-id="28.1" channel-id="28.1"'),
            PLAYLIST.replace(b'#EXTINF:', b'#KODIPROP:inputstream=x\n#EXTINF:'),
            b'x'*(LIVE_PLAYLIST_BYTES+1)):
            with self.subTest(length=len(wire)), self.assertRaises(PlaybackError):
                list(m3u(wire))

    def test_playlist_structural_caps_are_checked_even_after_a_valid_selected_route(self):
        for suffix in (b'#\n' * 29998, b'#' + b'a' * 16384 + b'\n',
                       b'#EXTINF:-1,Fixture\n/devices/elsewhere/channels/other/stream.mpg\n' * 10000):
            with self.subTest(length=len(suffix)), self.assertRaises(PlaybackError) as caught:
                live_url(ORIGIN, KEY, PUBLIC, DEVICES, PLAYLIST + suffix)
            self.assertEqual((caught.exception.code, caught.exception.stage), ('live_limit', 'playlist'))

    def test_live_join_reports_selected_identity_and_route_failures(self):
        selected_inventory = [dict(DeviceID='device', Channels=[dict(ID=KEY.channel_id, GuideNumber='28.1')])]
        unrelated = [dict(id='other', source_id='elsewhere', number=number) for number in ('30', '31')]
        self.assertEqual(live_url(ORIGIN, KEY, PUBLIC + unrelated, selected_inventory, PLAYLIST), (MEDIA, False))
        public_collision = PUBLIC + [dict(PUBLIC[0], source_id='elsewhere', number='99')]
        cases = (
            (unrelated, selected_inventory, PLAYLIST, 'live_identity_missing', 'channels'),
            (PUBLIC * 2, selected_inventory, PLAYLIST, 'live_identity_conflict', 'channels'),
            (PUBLIC + [dict(PUBLIC[0], number='99')], selected_inventory, PLAYLIST,
             'live_identity_conflict', 'channels'),
            (PUBLIC, selected_inventory * 2, PLAYLIST, 'live_identity_conflict', 'devices'),
            (PUBLIC, [dict(DeviceID='device', Channels=[dict(ID='wrong', GuideNumber='28.1')])],
             PLAYLIST, 'live_identity_conflict', 'devices'),
            (public_collision, selected_inventory, PLAYLIST, 'live_route_ambiguous', 'playlist'),
            (PUBLIC, selected_inventory, PLAYLIST + PLAYLIST.partition(b'\n')[2],
             'live_route_ambiguous', 'playlist'),
            (PUBLIC, selected_inventory, PLAYLIST.replace(b'/ANY/', b'/elsewhere/'),
             'live_route_missing', 'playlist'),
            (PUBLIC, selected_inventory, PLAYLIST + b'#KODIPROP:inputstream=private\n',
             'live_playlist_invalid', 'playlist'),
        )
        for channels, devices, wire, code, stage in cases:
            with self.subTest(code=code, stage=stage), self.assertRaises(PlaybackError) as caught:
                live_url(ORIGIN, KEY, channels, devices, wire)
            self.assertEqual((caught.exception.code, caught.exception.stage), (code, stage))
        pinned = PLAYLIST.replace(b'/ANY/', b'/device/')
        self.assertTrue(live_url(ORIGIN, KEY, public_collision, selected_inventory, pinned)[1])

    def test_library_typed_leaf_lookup_never_parses_row_id(self):
        item = record()
        browser = LibraryBrowser((item, record(id='other', provenance='import', created=99)))
        self.assertIsNone(browser.selected_recording())
        browser.set_mode('Recent')
        self.assertIs(browser.selected_recording(), item)
        browser.set_mode('All')
        self.assertTrue(browser.restore_recording_selection((item.namespace, item.provenance, item.id)))
        self.assertIs(browser.selected_recording(), item)
        browser.update(())
        self.assertIsNone(browser.selected_recording())
        with self.assertRaises(PlaybackError):
            LibraryRecording.selected(record(provenance='import'))


class Response:
    def __init__(self, body, mime='application/json', status=200):
        self.body = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = Message()
        self.headers['Content-Type'] = mime
        self.status = status
        self.closed = False

    def read1(self, amount):
        return self.body.read(amount)

    def close(self):
        self.closed = True


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request.full_url, request.get_method(), timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def status():
    return Response(dict(version='2026.10.24.0621'))


class LivePlaylistFixture:
    number = '2.1'
    metadata_paths = ['/status', '/api/v1/channels', '/devices']

    def __init__(self, *, number_only=False, stream_format='ts'):
        self.requests = []
        self.stream_format = stream_format
        self.any_export = f'/devices/ANY/channels.m3u?format={stream_format}&codec=copy'
        self.scoped_export = f'/devices/{SOURCE_B}/channels.m3u?format={stream_format}&codec=copy'
        self.ids = {source: self.number if number_only else label + '-' + self.number
                    for source, label in ((SOURCE_A, 'A'), (SOURCE_B, 'B'))}
        self.channels = [dict(id=channel, number=self.number, source_id=source)
                         for source, channel in self.ids.items()]
        self.devices = [dict(DeviceID=source, Channels=[dict(GuideNumber=self.number) if number_only else
                        dict(ID=channel, GuideNumber=self.number)]) for source, channel in self.ids.items()]
        self.scoped_body = self.playlist(SOURCE_B)

    @property
    def paths(self):
        return [url[len(ORIGIN):] for url, _, _ in self.requests]

    def media(self, source):
        channel_id = self.ids[SOURCE_B]
        suffix = 'hls/master.m3u8' if self.stream_format == 'hls' else 'stream.mpg'
        return f'{ORIGIN}/devices/{source}/channels/{channel_id}/{suffix}?format={self.stream_format}&codec=copy'

    def playlist(self, source):
        return (f'#EXTM3U\n#EXTINF:-1 channel-id="{self.ids[SOURCE_B]}" tvg-chno="{self.number}",Fixture\n'
                f'{self.media(source)}\n').encode()

    def open(self, request, *, timeout):
        self.requests.append((request.full_url, request.get_method(), timeout))
        if not request.full_url.startswith(ORIGIN + '/') or request.get_method() != 'GET':
            raise AssertionError('Unexpected fixture origin or method')
        path = request.full_url[len(ORIGIN):]
        if path == '/status':
            return status()
        if path == '/api/v1/channels':
            return Response(self.channels)
        if path == '/devices':
            return Response(self.devices)
        if path == self.scoped_export and isinstance(self.scoped_body, Exception):
            raise self.scoped_body
        if path in (self.any_export, self.scoped_export):
            return Response(self.playlist('ANY') if path == self.any_export else self.scoped_body, 'audio/x-mpegurl')
        raise AssertionError(f'Unexpected fixture request {path}')

    def prepare(self, *, require_source=True, start_oldest=False):
        key = ChannelKey(NS, SOURCE_B, self.ids[SOURCE_B])
        selected = replace(selection('live'), identity=key, require_source=require_source,
                           live_format=self.stream_format, live_hls_start_oldest=start_oldest)
        return PlaybackMetadataClient(CONFIG, opener=self).prepare(selected, 'fixture')


class MetadataTransport(unittest.TestCase):
    def test_incomplete_guide_exact_watch_revalidates_group_and_channel_before_export(self):
        for changed in ('none', 'missing exact catalog key', 'missing exact device channel', 'new source', 'number'):
            with self.subTest(changed=changed):
                fixture = LivePlaylistFixture()
                target = ChannelKey(NS, SOURCE_B, fixture.ids[SOURCE_B])
                group = frozenset(ChannelKey(NS, source, ident) for source, ident in fixture.ids.items())
                selected = replace(selection('live'), identity=target, require_source=True,
                                   expected_live_number=fixture.number, expected_live_group=group)
                if changed == 'missing exact catalog key':
                    fixture.channels.pop()
                elif changed == 'missing exact device channel':
                    fixture.devices[1]['Channels'][0]['ID'] = 'different-id'
                elif changed == 'new source':
                    fixture.channels.append(dict(id='new-id', source_id='HDHR-extra', number=fixture.number))
                elif changed == 'number':
                    fixture.channels[1]['number'] = fixture.devices[1]['Channels'][0]['GuideNumber'] = '9.1'
                client = PlaybackMetadataClient(CONFIG, opener=fixture)
                if changed == 'none':
                    descriptor = client.prepare(selected, 'fixture')
                    self.assertEqual(descriptor.url, fixture.media(SOURCE_B))
                    self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export, '/status'])
                else:
                    with self.assertRaises(PlaybackError) as caught:
                        client.prepare(selected, 'fixture')
                    stage = 'devices' if changed == 'missing exact device channel' else 'channels'
                    self.assertEqual(caught.exception.stage, stage)
                    self.assertEqual(fixture.paths, fixture.metadata_paths)

    def test_grouped_live_uses_scoped_export_when_any_export_is_unpinned(self):
        for number_only in (False, True):
            with self.subTest(number_only=number_only):
                fixture = LivePlaylistFixture(number_only=number_only)
                fixture.scoped_body += ('#EXTINF:-1 channel-id="3.1" tvg-chno="3.1",Other\n'
                                        f'/devices/{SOURCE_B}/channels/3.1/stream.mpg\n').encode()
                try:
                    descriptor = fixture.prepare()
                except PlaybackError as exc:
                    self.fail(f'{exc.code} at {exc.stage}; fixture requests={fixture.paths}')
                self.assertEqual(descriptor.url, fixture.media(SOURCE_B))
                self.assertTrue(descriptor.source_pinned)
                self.assertEqual(descriptor.live_scope.advertised_source, SOURCE_B)
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export, '/status'])
                self.assertTrue(all(method == 'GET' and 0 < limit <= 5 for _, method, limit in fixture.requests))

    def test_live_uses_fresh_duplicate_identity_to_scope_an_independent_selection(self):
        for duplicate_id in (False, True):
            with self.subTest(duplicate_id=duplicate_id):
                fixture = LivePlaylistFixture(number_only=not duplicate_id)
                if duplicate_id:
                    fixture.channels[0].update(id=fixture.ids[SOURCE_B], number='9.1')
                    fixture.devices[0]['Channels'] = [dict(ID=fixture.ids[SOURCE_B], GuideNumber='9.1')]
                descriptor = fixture.prepare(require_source=False)
                self.assertEqual(descriptor.url, fixture.media(SOURCE_B))
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export, '/status'])

    def test_independent_source_with_distinct_ids_keeps_any_export(self):
        fixture = LivePlaylistFixture()
        descriptor = fixture.prepare(require_source=False)
        self.assertEqual(descriptor.url, fixture.media('ANY'))
        self.assertFalse(descriptor.source_pinned)
        self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.any_export, '/status'])

    def test_hls_always_requests_the_exact_source_export(self):
        for require_source in (False, True):
            with self.subTest(require_source=require_source):
                fixture = LivePlaylistFixture(stream_format='hls')
                descriptor = fixture.prepare(require_source=require_source)
                self.assertEqual(descriptor.url, fixture.media(SOURCE_B))
                self.assertEqual(descriptor.mime, 'application/vnd.apple.mpegurl')
                self.assertEqual(descriptor.live_scope.advertised_source, SOURCE_B)
                self.assertIs(descriptor.source_pinned, True)
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export, '/status'])

    def test_hls_exact_source_accepts_proven_number_alias_and_relative_advertisement(self):
        source = 'M3U-Custom'
        key = ChannelKey(NS, source, 'channel-42')
        selected = replace(selection('live'), identity=key, require_source=True, live_format='hls')
        channels = [dict(id=key.channel_id, source_id=source, number='42')]
        devices = [dict(DeviceID=source, Channels=[dict(ID=key.channel_id, GuideNumber='42')])]
        url = f'/devices/{source}/channels/42/hls/master.m3u8?codec=copy'
        entry = f'#EXTM3U\n#EXTINF:-1 channel-id="42" tvg-chno="42",Fixture\n{url}\n'.encode()
        for body in (entry, entry.replace(b'channel-id="42"', b'channel-id="41"')):
            with self.subTest(body=body):
                opener = Opener([status(), Response(channels), Response(devices),
                                 Response(body, 'audio/x-mpegurl'), status()])
                client = PlaybackMetadataClient(CONFIG, opener=opener)
                if body == entry:
                    descriptor = client.prepare(selected, 'fixture')
                    self.assertEqual(descriptor.url, ORIGIN + url)
                    self.assertTrue(descriptor.source_pinned)
                else:
                    with self.assertRaises(PlaybackError) as caught:
                        client.prepare(selected, 'fixture')
                    self.assertEqual((caught.exception.code, caught.exception.stage),
                                     ('live_identity_conflict', 'playlist'))

    def test_unsupported_live_preference_never_reaches_transport(self):
        for mode in ({'live_format': 'dash'}, {'live_format': 'hls', 'live_hls_player': 'ffmpegdirect'},
                     {'live_format': 'hls', 'live_hls_player': True}):
            with self.subTest(mode=mode):
                opener = Opener([])
                selected = replace(selection('live'), **mode)
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'fixture')
                self.assertEqual(opener.requests, [])

    def test_scoped_hls_rejects_unsafe_or_mismatched_advertised_master(self):
        fixture = LivePlaylistFixture(stream_format='hls')
        body = fixture.scoped_body
        exact = fixture.media(SOURCE_B).encode()
        for url in (
                exact.replace(b'/hls/master.m3u8', b'/stream.mpg'),
                exact.replace(b'/hls/master.m3u8', b'/hls/stream.m3u8'),
                exact.replace(b'/hls/master.m3u8', b'/hls/%2e%2e/hls/master.m3u8'),
                exact.replace(b'format=hls', b'format=ts'),
                exact.replace(b'codec=copy', b'codec=h264'),
                exact + b'&codec=copy',
                exact + b'&bitrate=4000',
                exact + b'&token=private',
                exact + b'#private',
                exact.replace(ORIGIN.encode(), b'http://elsewhere.invalid:8089'),
                exact.replace(b':8089', b':8090'),
                fixture.media('ANY').encode(),
                fixture.media(SOURCE_A).encode()):
            with self.subTest(url=url):
                fixture.requests.clear()
                fixture.scoped_body = body.replace(exact, url)
                self.assertNotEqual(body, fixture.scoped_body)
                with self.assertRaises(PlaybackError) as caught:
                    fixture.prepare(require_source=False, start_oldest=True)
                self.assertEqual((caught.exception.code, caught.exception.stage), ('live_route_missing', 'playlist'))
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export])
        for extra, code in ((fixture.playlist('ANY'), 'live_route_missing'),
                            (fixture.playlist(SOURCE_A), 'live_route_missing'),
                            (body, 'live_route_ambiguous')):
            fixture.requests.clear()
            fixture.scoped_body = body + extra.partition(b'\n')[2]
            with self.assertRaises(PlaybackError) as caught:
                fixture.prepare(start_oldest=True)
            self.assertEqual((caught.exception.code, caught.exception.stage), (code, 'playlist'))
            self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export])

    def test_scoped_live_rejects_crossed_or_unbound_routes_and_ambiguous_output(self):
        fixture = LivePlaylistFixture(number_only=True)
        exact = fixture.scoped_body
        for body, code in (
                (fixture.playlist('ANY'), 'live_route_missing'),
                (fixture.playlist(SOURCE_A), 'live_route_missing'),
                (exact + fixture.playlist(SOURCE_A).partition(b'\n')[2], 'live_route_missing'),
                (exact.replace(ORIGIN.encode(), b'http://elsewhere.invalid'), 'live_route_missing'),
                (exact.replace(b'/2.1/stream', b'/2.2/stream'), 'live_identity_conflict'),
                (exact.replace(b'tvg-chno="2.1"', b'tvg-chno="2.2"'), 'live_identity_conflict'),
                (exact.replace(b' tvg-chno="2.1"', b''), 'live_identity_conflict'),
                (exact.replace(b'channel-id="2.1"', b'channel-id="2.2"'), 'live_identity_conflict'),
                (exact + exact.partition(b'\n')[2], 'live_route_ambiguous'),
                (b'#EXTM3U\n', 'live_route_missing')):
            with self.subTest(body=body):
                fixture.requests.clear()
                fixture.scoped_body = body
                with self.assertRaises(PlaybackError) as caught:
                    fixture.prepare()
                self.assertEqual((caught.exception.code, caught.exception.stage), (code, 'playlist'))
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export])

        # A pinned URI does not authorize source-local number evidence if the
        # response came from the global export.
        key = ChannelKey(NS, SOURCE_B, fixture.number)
        with self.assertRaises(PlaybackError) as caught:
            live_url(ORIGIN, key, fixture.channels, fixture.devices, exact)
        self.assertEqual((caught.exception.code, caught.exception.stage), ('live_identity_conflict', 'devices'))

    def test_live_rejects_conflicting_source_evidence_before_requesting_playlist(self):
        for case in ('crossed inventory', 'wrong number', 'ID absent', 'duplicate inventory',
                     'duplicate catalog number', 'missing catalog key'):
            with self.subTest(case=case):
                fixture = LivePlaylistFixture(number_only=case in ('duplicate inventory', 'duplicate catalog number'))
                selected = fixture.devices[1]['Channels'][0]
                if case == 'crossed inventory':
                    selected['ID'] = fixture.ids[SOURCE_A]
                elif case == 'wrong number':
                    selected['GuideNumber'] = '2.2'
                elif case == 'ID absent':
                    del selected['ID']  # B-2.1 cannot use number-only proof for 2.1.
                elif case == 'duplicate inventory':
                    fixture.devices[1]['Channels'].append(dict(selected))
                elif case == 'duplicate catalog number':
                    fixture.channels.append(dict(fixture.channels[1], id='other'))
                else:
                    fixture.channels.pop()
                with self.assertRaises(PlaybackError) as caught:
                    fixture.prepare()
                expected = (('live_identity_missing', 'channels') if case == 'missing catalog key'
                            else ('live_identity_conflict', 'devices'))
                self.assertEqual((caught.exception.code, caught.exception.stage), expected)
                self.assertEqual(fixture.paths, fixture.metadata_paths)

    def test_failed_scoped_export_never_retries_any_or_another_source(self):
        for error, code in (
                (HTTPError(ORIGIN, 404, 'private', Message(), io.BytesIO()), 'live_http'),
                (HTTPError(ORIGIN, 302, 'private', Message(), io.BytesIO()), 'live_http'),
                (TimeoutError('private'), 'timeout')):
            with self.subTest(error=type(error), code=code):
                fixture = LivePlaylistFixture()
                fixture.scoped_body = error
                with self.assertRaises(PlaybackError) as caught:
                    fixture.prepare()
                self.assertEqual((caught.exception.code, caught.exception.stage), (code, 'playlist'))
                self.assertEqual(caught.exception.http_status, error.code if isinstance(error, HTTPError) else None)
                self.assertEqual(fixture.paths, fixture.metadata_paths + [fixture.scoped_export])

    def test_reporter_size_live_catalog_inventory_and_playlist(self):
        channels, devices, playlist = large_live_fixture(ORIGIN)
        self.assertEqual((len(channels), len(devices), sum(len(d['Channels']) for d in devices)),
                         (7784, 4, 7769))
        self.assertGreater(len(playlist), 2 * 1024 * 1024)
        picked = replace(selection('live'), identity=ChannelKey(NS, 'M3U-Synthetic-0', 'fixture-00000'))
        responses = [status(), Response(channels), Response(devices), Response(playlist, 'audio/x-mpegurl'), status()]
        opener = Opener(responses)
        descriptor = PlaybackMetadataClient(CONFIG, opener=opener).prepare(picked, 'synthetic')
        self.assertEqual(descriptor.resolved_label, '65.2 Fixture station 00000')
        self.assertEqual(descriptor.live_scope.advertised_source, 'ANY')
        self.assertEqual([url[len(ORIGIN):] for url, _, _ in opener.requests], [
            '/status', '/api/v1/channels', '/devices',
            '/devices/ANY/channels.m3u?format=ts&codec=copy', '/status'])
        self.assertTrue(all(method == 'GET' and 0 < limit <= 5 for _, method, limit in opener.requests))
        self.assertTrue(all(response.closed for response in responses))

    def test_large_catalog_with_unrelated_opaque_ids_keeps_exact_watch(self):
        channels, devices, playlist = large_live_fixture(ORIGIN)
        # The catalog can include hidden channels that the export omits.
        # These unrelated identities are valid catalog strings but unusable in a URL.
        channels.extend((dict(id='custom/regional', source_id='M3U-Synthetic-0', number='90', hidden=True),
                         dict(id='regional', source_id='M3U-Regional/Fixture', number='91', hidden=True)))
        picked = replace(selection('live'), identity=ChannelKey(NS, 'M3U-Synthetic-0', 'fixture-00000'))
        opener = Opener([status(), Response(channels), Response(devices),
                         Response(playlist, 'audio/x-mpegurl'), status()])
        descriptor = PlaybackMetadataClient(CONFIG, opener=opener).prepare(picked, 'synthetic')
        self.assertEqual(descriptor.url,
                         ORIGIN + '/devices/ANY/channels/fixture-00000/stream.mpg?format=ts&codec=copy')
        self.assertEqual(descriptor.resolved_label, '65.2 Fixture station 00000')
        self.assertEqual([url[len(ORIGIN):] for url, _, _ in opener.requests], [
            '/status', '/api/v1/channels', '/devices',
            '/devices/ANY/channels.m3u?format=ts&codec=copy', '/status'])

    def test_catalog_does_not_discard_unusable_rows_that_could_conflict(self):
        for row in (
                dict(id='B-2.1', source_id='M3U-Regional/Fixture', number='70'),
                dict(id='2.1', source_id='M3U-Regional/Fixture', number='70'),
                dict(id='regional/fixture', source_id=SOURCE_A, number='2.1'),
                dict(id='regional/fixture', source_id=SOURCE_A, number=None),
                dict(id=None, source_id=SOURCE_A, number='70')):
            with self.subTest(row=row):
                fixture = LivePlaylistFixture()
                fixture.channels.append(row)
                with self.assertRaises(PlaybackError) as caught:
                    fixture.prepare()
                self.assertEqual((caught.exception.code, caught.exception.stage), ('live_identity_conflict', 'channels'))
                self.assertEqual(fixture.paths, fixture.metadata_paths)

    def test_live_reader_distinguishes_closed_endpoint_limit_and_parse_failures(self):
        cases = [
            ([URLError('private host and path')], 'live_transport', 'channels'),
            ([URLError(TimeoutError('private'))], 'timeout', 'channels'),
            ([URLError(SocketTimeout('private'))], 'timeout', 'channels'),
            ([Response(b'<html>private</html>', 'text/html')], 'live_representation', 'channels'),
            ([Response(b'{"id":"duplicate","id":"private"}')], 'live_json', 'channels'),
            ([Response(b'\xffprivate')], 'live_json', 'channels'),
            ([Response({'items': PUBLIC}), Response(DEVICES)], 'live_shape', 'channels'),
            ([Response(b'[' * 33 + b']' * 33)], 'live_limit', 'channels'),
            ([Response(b'[' + b'0,' * 180000 + b'0]')], 'live_limit', 'channels'),
            ([Response(b'x' * (4 * 1024 * 1024 + 1))], 'live_limit', 'channels'),
            ([Response(PUBLIC), Response(b'[' + b'0,' * 300000 + b'0]')], 'live_limit', 'devices'),
            ([Response(PUBLIC), Response(b'x' * (4 * 1024 * 1024 + 1))], 'live_limit', 'devices'),
            ([Response(PUBLIC), Response(DEVICES), Response(b'x' * (LIVE_PLAYLIST_BYTES + 1), 'audio/x-mpegurl')],
             'live_limit', 'playlist'),
            ([Response(PUBLIC), Response(DEVICES), Response(b'private', 'audio/x-mpegurl')],
             'live_playlist_invalid', 'playlist'),
            ([Response(PUBLIC), Response(DEVICES), TimeoutError('private')], 'timeout', 'playlist'),
        ]
        for responses, code, stage in cases:
            opener = Opener([status(), *responses])
            with self.subTest(code=code, stage=stage, responses=len(responses)):
                with self.assertRaises(PlaybackError) as caught:
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection('live'), 'synthetic')
                self.assertEqual((caught.exception.code, caught.exception.stage), (code, stage))
                self.assertNotIn('private', str(caught.exception))
                self.assertEqual(len(opener.requests), 1 + len(responses))

        path = '/devices/ANY/channels.m3u?format=ts&codec=copy'
        wire = b'x' * LIVE_PLAYLIST_BYTES
        reader = PlaybackMetadataClient(CONFIG, opener=Opener([Response(wire, 'audio/x-mpegurl')]))
        self.assertEqual(reader._get(path, playlist=True, live_stage='playlist'), wire)

    def test_live_status_bookend_reports_its_own_stage_and_http_status(self):
        error = HTTPError(ORIGIN, 503, 'private', Message(), io.BytesIO(b'private'))
        opener = Opener([status(), Response(PUBLIC), Response(DEVICES),
                         Response(PLAYLIST, 'audio/x-mpegurl'), error])
        with self.assertRaises(PlaybackError) as caught:
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection('live'), 'synthetic')
        self.assertEqual((caught.exception.code, caught.exception.stage, caught.exception.http_status),
                         ('live_http', 'status_recheck', 503))
        self.assertEqual(len(opener.requests), 5)
        self.assertTrue(error.fp.closed)
        for invalid in ('503', True, 900, -1):
            self.assertIsNone(PlaybackError('live_http', 'status', http_status=invalid).http_status)

    def test_live_redirect_handler_preserves_only_the_status(self):
        body = io.BytesIO(b'private')
        with self.assertRaises(MetadataError) as refusal:
            _NoRedirect().redirect_request(None, body, 302, 'private', Message(), 'http://private/')
        self.assertTrue(body.closed)
        opener = Opener([status(), refusal.exception])
        with self.assertRaises(PlaybackError) as caught:
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection('live'), 'synthetic')
        self.assertEqual((caught.exception.code, caught.exception.stage, caught.exception.http_status),
                         ('live_http', 'channels', 302))
        self.assertEqual(len(opener.requests), 2)
        self.assertNotIn('private', str(caught.exception))

    def test_completed_prepare_only_four_metadata_gets_never_hls_head_or_segments(self):
        responses = [status(), Response(FILE), Response(EPISODES), status()]
        opener = Opener(responses)
        descriptor = PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection(), 'attempt')
        self.assertEqual([r[0][len(ORIGIN):] if r[0].startswith(ORIGIN) else r[0] for r in opener.requests],
            ['/status', '/dvr/files/file-A?raw=false', '/api/v1/episodes?source=recordings', '/status'])
        self.assertTrue(all(r[1] == 'GET' and 0 < r[2] <= 5 for r in opener.requests))
        self.assertTrue(all(r.closed for r in responses))
        self.assertEqual(descriptor.url, ORIGIN+'/dvr/files/file-A/hls')
        self.assertNotIn(ORIGIN, repr(descriptor))
        self.assertFalse(descriptor.resume_sync)
        self.assertEqual(descriptor.recording, LibraryRecording(NS, 'dvr', 'file-A'))
        self.assertEqual(descriptor.selection.identity.provenance, 'unknown')

    def test_partial_play_proves_only_selected_recording_via_documented_show_scope(self):
        selected = replace(selection(), partial=True,
                           identity=LibraryRecording(NS, 'unknown', 'file-A', 'p'))
        file = dict(FILE, Airing={'SeriesID': 'show-42', 'ProgramID': 'p'})
        opener = Opener([status(), Response(file),
                         Response([dict(EPISODES[0], show_id='show-42')]), status()])
        descriptor = PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a')
        self.assertEqual(descriptor.url, ORIGIN + '/dvr/files/file-A/hls')
        self.assertEqual(descriptor.start_offset, 0)
        self.assertEqual([r[0][len(ORIGIN):] for r in opener.requests], [
            '/status', '/dvr/files/file-A?raw=false',
            '/api/v1/shows/show-42/episodes?source=recordings', '/status'])

    def test_partial_show_lookup_rejects_ambiguous_mismatched_and_bad_replies(self):
        selected = replace(selection(), partial=True,
                           identity=LibraryRecording(NS, 'unknown', 'file-A', 'p'))
        file = dict(FILE, Airing={'SeriesID': 'show-42', 'ProgramID': 'p'})
        for payload in ([], EPISODES * 2, None, [dict(EPISODES[0], source='imports')],
                        [dict(EPISODES[0], show_id='other')], [dict(EPISODES[0], program_id='other')]):
            with self.subTest(payload=payload):
                opener = Opener([status(), Response(file), Response(payload)])
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a')
                self.assertEqual(len(opener.requests), 3)
        for bad_file in (dict(file, Completed=False), dict(file, Corrupt=True),
                         dict(file, Airing={'ProgramID': 'reused'})):
            with self.subTest(file=bad_file):
                opener = Opener([status(), Response(bad_file)])
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a')
                self.assertEqual(len(opener.requests), 2)

    def test_partial_exact_detail_needs_explicit_recording_source_or_original_fallback(self):
        selected = replace(selection(), partial=True,
                           identity=LibraryRecording(NS, 'unknown', 'file-A', 'p'))
        no_episode = HTTPError(ORIGIN, 404, '', Message(), io.BytesIO())
        movie = dict(EPISODES[0], source='recordings')
        opener = Opener([status(), Response(FILE), no_episode, Response(movie), status()])
        self.assertEqual(PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a').start_offset, 0)
        self.assertEqual([r[0][len(ORIGIN):] for r in opener.requests],
                         ['/status', '/dvr/files/file-A?raw=false', '/api/v1/episodes/file-A',
                          '/api/v1/movies/file-A', '/status'])
        thumbnail_only = dict(EPISODES[0], thumbnail_url='/dvr/files/file-A/preview.jpg')
        opener = Opener([status(), Response(FILE), Response(thumbnail_only), Response(EPISODES), status()])
        self.assertEqual(PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a').start_offset, 0)
        self.assertTrue(opener.requests[3][0].endswith('/api/v1/episodes?source=recordings'))
        for bad in (dict(movie, source='imports'), dict(movie, id='other'), {'id':'file-A'}, None):
            with self.subTest(bad=bad):
                opener = Opener([status(), Response(FILE), Response(bad)])
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a')
                self.assertEqual(len(opener.requests), 3)

    def test_partial_movie_scope_does_not_download_a_mixed_library(self):
        selected = replace(selection(), partial=True,
                           identity=LibraryRecording(NS, 'unknown', 'file-A', 'p'))
        file = dict(FILE, Airing=dict(ProgramID='p', Categories=['Movie']))
        opener = Opener([status(), Response(file), Response(EPISODES[0]),
                         Response(EPISODES), status()])
        self.assertEqual(PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a').start_offset, 0)
        self.assertEqual([r[0][len(ORIGIN):] for r in opener.requests], [
            '/status', '/dvr/files/file-A?raw=false', '/api/v1/episodes/file-A',
            '/api/v1/movies?source=recordings', '/status'])

    def test_complete_list_can_recover_from_legacy_body_or_token_budget_only_for_play(self):
        selected = replace(selection(), identity=LibraryRecording(NS, 'unknown', 'file-A', 'p'))
        file = dict(FILE, GroupID='group-42', Airing={'SeriesID': 'series-42', 'ProgramID': 'p'})
        for budget_exhausted in (b'[' + b'0,'*100001 + b'0]', b' '*(4*1024*1024+1)):
            with self.subTest(response_size=len(budget_exhausted)):
                opener = Opener([status(), Response(file), Response(budget_exhausted),
                                 Response([dict(EPISODES[0], show_id='group-42')]), status()])
                self.assertEqual(PlaybackMetadataClient(CONFIG, opener=opener).prepare(
                    selected, 'a').start_offset, 0)
                self.assertTrue(opener.requests[3][0].endswith(
                    '/api/v1/shows/group-42/episodes?source=recordings'))
                opener = Opener([status(), Response(file), Response(budget_exhausted)])
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(
                        replace(selected, resume=True), 'a')
                self.assertEqual(len(opener.requests), 3)
        for bad in ({}, [], EPISODES*2, [dict(EPISODES[0], source='imports')],
                    b'[{"id":"file-A","id":"different"}]'):
            with self.subTest(bad=bad):
                opener = Opener([status(), Response(file), Response(bad)])
                with self.assertRaises(PlaybackError):
                    PlaybackMetadataClient(CONFIG, opener=opener).prepare(selected, 'a')
                self.assertEqual(len(opener.requests), 3)

    def test_indexed_play_does_not_follow_a_changed_dvr_build(self):
        chosen = replace(selection(), partial=True, expected_build='2026.10.23.1200')
        opener = Opener([status()])
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(chosen, 'a')
        self.assertEqual([url for url, _, _ in opener.requests], [ORIGIN + '/status'])

    def test_partial_resume_refused_without_metadata_reads(self):
        opener = Opener([])
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(
                replace(selection(), partial=True, resume=True), 'a')
        self.assertFalse(opener.requests)

    def test_explicit_resume_uses_fresh_join_but_play_still_starts_at_zero(self):
        episodes = [dict(EPISODES[0], playback_time=42, duration=148.2, watched=False)]
        for resume, expected in ((False, 0), (True, 42)):
            with self.subTest(resume=resume):
                opener = Opener([status(), Response(FILE), Response(episodes), status()])
                picked = replace(selection(), resume=resume)
                desc = PlaybackMetadataClient(CONFIG, opener=opener).prepare(picked, 'attempt')
                self.assertEqual(desc.start_offset, expected)
                self.assertEqual(desc.start_from_beginning, not resume)
                self.assertFalse(desc.resume_sync)
                self.assertEqual([req[1] for req in opener.requests], ['GET'] * 4)

    def test_no_resume_for_missing_watched_or_out_of_range_progress(self):
        for changes in ({'watched': True}, {'watched': None}, {'playback_time': 0},
                        {'playback_time': True}, {'playback_time': -2}, {'playback_time': 150},
                        {'duration': 40}, {'duration': '148'}):
            current = dict(EPISODES[0], playback_time=42, duration=200, watched=False)
            current.update(changes)
            opener = Opener([status(), Response(FILE), Response([current])])
            with self.subTest(changes=changes), self.assertRaises(PlaybackError) as caught:
                PlaybackMetadataClient(CONFIG, opener=opener).prepare(replace(selection(), resume=True), 'attempt')
            self.assertEqual(caught.exception.code, 'resume_unavailable')

    def test_resume_refuses_missing_programme_or_reused_file_id(self):
        saved = dict(playback_time=42, duration=148.2, watched=False)
        for episode, file in (
            (dict(saved, id='file-A'), FILE),
            (dict(saved, id='file-A', program_id='replacement'),
             dict(FILE, Airing={'ProgramID': 'replacement'})),
        ):
            opener = Opener([status(), Response(file), Response([episode])])
            picked = replace(selection(), resume=True,
                             identity=LibraryRecording.selected(record(progress_program='p')))
            with self.subTest(episode=episode), self.assertRaises(PlaybackError) as caught:
                PlaybackMetadataClient(CONFIG, opener=opener).prepare(picked, 'attempt')
            self.assertEqual(caught.exception.code, 'resume_unavailable')
            self.assertEqual(len(opener.requests), 3)

    def test_live_prepare_does_not_check_global_activity_or_open_stream(self):
        for source in ('ANY', KEY.source_id):
            with self.subTest(source=source):
                playlist = PLAYLIST.replace(b'/devices/ANY/', f'/devices/{source}/'.encode())
                opener = Opener([status(), Response(PUBLIC), Response(DEVICES),
                    Response(playlist, 'audio/x-mpegurl'), status()])
                descriptor = PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection('live'), 'live-attempt')
                self.assertEqual(descriptor.url, MEDIA.replace('/devices/ANY/', f'/devices/{source}/'))
                self.assertIs(descriptor.source_pinned, source != 'ANY')
                self.assertEqual(descriptor.live_scope.advertised_source, source)
                self.assertEqual(descriptor.live_scope.build, '2026.10.24.0621')
                self.assertTrue(descriptor.live_scope.matches(KEY, descriptor.source_pinned))
                self.assertEqual(descriptor.availability, 'UNKNOWN')
                self.assertEqual([r[0][len(ORIGIN):] for r in opener.requests],[
                    '/status','/api/v1/channels','/devices',
                    '/devices/ANY/channels.m3u?format=ts&codec=copy','/status'])
                self.assertTrue(all(r[1]=='GET' for r in opener.requests))

    def test_grouped_guide_watch_requires_advertised_exact_source(self):
        from guide_parity_fixture import SOURCE_A, SOURCE_B, catalog

        channels = catalog()
        devices = [dict(DeviceID=source, Channels=[dict(ID=row['id'], GuideNumber=row['number'])
                    for row in channels if row['source_id'] == source]) for source in (SOURCE_A, SOURCE_B)]
        target = ChannelKey(NS, SOURCE_B, 'B-2.1')
        picked = replace(selection('live'), identity=target, require_source=True)

        def client(source):
            path = f'/devices/{source}/channels/{target.channel_id}/stream.mpg'
            playlist = f'#EXTM3U\n#EXTINF:-1 channel-id="B-2.1" tvg-chno="2.1",Fixture\n{path}\n'.encode()
            opener = Opener([status(), Response(channels), Response(devices),
                             Response(playlist, 'audio/x-mpegurl'), status()])
            self.addCleanup(lambda: self.assertTrue(all(method == 'GET' and 'stream.mpg' not in url
                                                        for url, method, _ in opener.requests)))
            return PlaybackMetadataClient(CONFIG, opener=opener)

        exact = client(SOURCE_B).prepare(picked, 'fixture')
        self.assertEqual(exact.selection.identity, target)
        self.assertEqual(exact.live_scope.advertised_source, SOURCE_B)
        self.assertTrue(exact.source_pinned)
        for source in ('ANY', SOURCE_A):
            with self.subTest(source=source), self.assertRaises(PlaybackError) as caught:
                client(source).prepare(picked, 'fixture')
            self.assertEqual((caught.exception.code, caught.exception.stage), ('live_route_missing', 'playlist'))

    def test_named_404_missing_no_public_or_media_follow(self):
        opener = Opener([status(), HTTPError(ORIGIN, 404, 'secret', Message(), io.BytesIO())])
        with self.assertRaises(PlaybackError) as caught:
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection(), 'a')
        self.assertEqual(caught.exception.code, 'file_missing')
        self.assertEqual(len(opener.requests), 2)

    def test_metadata_redirect_html_duplicate_json_encoding_and_size_refused(self):
        bads = [Response(b'', status=302), Response(b'<html>', 'text/html'),
                Response(b'{"version":"a","version":"b"}'), Response(b'x'*(4*1024*1024+1))]
        encoded = status()
        encoded.headers['Content-Encoding'] = 'gzip'
        bads.append(encoded)
        for bad in bads:
            opener = Opener([bad])
            with self.subTest(bad=bad), self.assertRaises(PlaybackError):
                PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection(), 'a')
            self.assertTrue(bad.closed)
            self.assertEqual(len(opener.requests), 1)

    def test_status_floor_source_namespace_change_and_cancellation(self):
        for version in ('2026.08.07.0345', '2026.02.30.1200', 'bad'):
            with self.assertRaises(PlaybackError):
                PlaybackMetadataClient(CONFIG, opener=Opener([Response(dict(version=version))])).prepare(selection(), 'a')
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(CONFIG, cancelled=lambda: True, opener=Opener([])).prepare(selection(), 'a')
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(replace(CONFIG, namespace='other'), opener=Opener([])).prepare(selection(), 'a')
        opener = Opener([status(), Response(FILE), Response(EPISODES), Response(dict(version='2026.10.25.0100'))])
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(CONFIG, opener=opener).prepare(selection(), 'a')

    def test_total_and_per_request_deadline_checked_before_acceptance(self):
        clock = [0.0]
        response = status()
        original = response.read1
        def slow(amount):
            clock[0] += 6
            return original(amount)
        response.read1 = slow
        with self.assertRaises(PlaybackError):
            PlaybackMetadataClient(CONFIG, opener=Opener([response]), clock=lambda: clock[0]).prepare(selection(), 'a')
        self.assertTrue(response.closed)


class Worker(unittest.TestCase):
    def test_coalesces_pending_reads_discards_old_result_and_close_does_not_join(self):
        entered, release, done = Event(), Event(), Event()
        calls, threads = [], []
        class Client:
            def __init__(self, config, cancelled):
                self.cancelled = cancelled
            def prepare(self, selected, attempt):
                calls.append(attempt)
                threads.append(get_ident())
                if attempt == 'a':
                    entered.set()
                    release.wait(2)
                if attempt == 'c':
                    done.set()
                return PlaybackDescriptor(selected, 'private', 'video/mp2t', attempt, 0)
        worker = PlaybackWorker(CONFIG, client_factory=Client)
        self.addCleanup(worker.close)
        worker.submit(selection(), 'a')
        self.assertTrue(entered.wait(2))
        worker.submit(selection(), 'b')
        worker.submit(selection(), 'c')
        release.set()
        self.assertTrue(done.wait(2))
        deadline, result = time.monotonic()+2, None
        while result is None and time.monotonic() < deadline:
            result = worker.poll()
            time.sleep(.001)
        self.assertEqual(result.attempt, 'c')
        self.assertEqual(calls, ['a', 'c'])
        self.assertTrue(all(t != get_ident() for t in threads))
        worker.close()
        self.assertFalse(worker.submit(selection(), 'd'))

    def test_close_inflight_suppresses_publication_without_owner_wait(self):
        entered, release = Event(), Event()
        class Client:
            def __init__(self, *args):
                pass
            def prepare(self, selected, attempt):
                entered.set()
                release.wait(2)
                return PlaybackDescriptor(selected, 'private', 'video/mp2t', attempt, 0)
        worker = PlaybackWorker(CONFIG, client_factory=Client)
        worker.submit(selection(), 'a')
        self.assertTrue(entered.wait(2))
        worker.close()
        self.assertIsNone(worker.poll())
        release.set()


class RecordingFilePlayback(unittest.TestCase):
    PATH = 'TV/Fixture Show/Café & friends.mpg'
    STREAM = ORIGIN + '/dvr/files/file-A/hls'
    GETS = ['/status', '/dvr/files/file-A?raw=false', '/api/v1/episodes?source=recordings', '/status']

    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.root = self.workspace / 'recordings'
        self.video = self.root / self.PATH
        self.video.parent.mkdir(parents=True)
        self.video.touch()

    def worker_with(self, file, episodes=EPISODES):
        requests = []

        def client(config, cancelled):
            opener = Opener([status(), Response(file), Response(episodes), status()])
            requests.append(opener.requests)
            return PlaybackMetadataClient(config, cancelled, opener=opener)

        worker = PlaybackWorker(CONFIG, client_factory=client)
        self.addCleanup(worker.close)
        return worker, requests

    def result_from(self, worker):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = worker.poll()
            if result is not None:
                return result
            time.sleep(.001)
        self.fail('Playback result missing')

    def assert_stream(self, result, *, notified):
        self.assertIsNone(result.error)
        self.assertEqual(result.descriptor.url, self.STREAM)
        self.assertEqual(result.descriptor.mime, 'application/vnd.apple.mpegurl')
        self.assertEqual(result.descriptor.transport, 'native_http')
        self.assertIsNone(result.descriptor.recording_path)
        self.assertIs(result.direct_fallback, notified)

    def test_completed_file_with_or_without_sidecar_and_explicit_resume(self):
        episodes = [dict(EPISODES[0], playback_time=42, duration=148, watched=False)]
        worker, requests = self.worker_with(dict(FILE, Path=self.PATH), episodes)
        for resume in (False, True):
            if resume:
                self.video.with_suffix('.edl').write_text('10 20 3\n')
            worker.submit(replace(selection(), resume=resume), str(resume), recordings_root=str(self.root) + '/')
            result = self.result_from(worker)
            self.assertIsNone(result.error)
            self.assertFalse(result.direct_fallback)
            descriptor = result.descriptor
            self.assertEqual((descriptor.url, descriptor.mime, descriptor.transport),
                             (str(self.video.resolve()), 'video/mpeg', 'native_file'))
            self.assertEqual(descriptor.start_offset, 42 if resume else 0)
            self.assertIsNone(descriptor.recording_path)
            self.assertNotIn(self.PATH, repr(descriptor))
            self.assertEqual(descriptor.recording, LibraryRecording(NS, 'dvr', 'file-A'))
        self.assertEqual([[url[len(ORIGIN):] for url, _, _ in attempt] for attempt in requests], [self.GETS] * 2)
        self.assertTrue(all(method == 'GET' for attempt in requests for _, method, _ in attempt))

    def test_streaming_and_unset_root_skip_all_direct_file_checks(self):
        worker, requests = self.worker_with(dict(FILE, Path=self.PATH))
        with patch('channels_dvr.playback_worker.probe_recording') as probe:
            worker.submit(selection(), 'streaming')
            self.assert_stream(self.result_from(worker), notified=False)
            worker.submit(selection(), 'unset', recordings_root='')
            self.assert_stream(self.result_from(worker), notified=False)
        probe.assert_not_called()
        self.assertEqual([len(attempt) for attempt in requests], [4, 4])

    def test_missing_invalid_or_unsupported_direct_file_keeps_checked_stream(self):
        for file in (FILE, dict(FILE, Path={'path': self.PATH}), dict(FILE, Path='TV/not-there.mpg'),
                     dict(FILE, Path='/outside/recording.mpg'), dict(FILE, Path='TV/fixture.strm')):
            with self.subTest(file=file):
                worker, requests = self.worker_with(file)
                worker.submit(selection(), 'attempt', recordings_root=str(self.root))
                self.assert_stream(self.result_from(worker), notified=True)
                self.assertEqual(len(requests[0]), 4)
        worker, requests = self.worker_with(dict(FILE, Path=self.PATH))
        worker.submit(selection(), 'vfs', recordings_root='smb://host/share')
        self.assert_stream(self.result_from(worker), notified=True)
        self.assertEqual(len(requests[0]), 4)

    def test_failed_identity_or_resume_never_probes_or_starts(self):
        worker, _ = self.worker_with(dict(FILE, ID='different', Path=self.PATH))
        resume_worker, _ = self.worker_with(dict(FILE, Path=self.PATH))
        with patch('channels_dvr.playback_worker.probe_recording') as probe:
            worker.submit(selection(), 'id', recordings_root=str(self.root))
            resume_worker.submit(replace(selection(), resume=True), 'resume', recordings_root=str(self.root))
            for expected, active in (('metadata_rejected', worker), ('resume_unavailable', resume_worker)):
                result = self.result_from(active)
                self.assertEqual(result.error, expected)
                self.assertIsNone(result.descriptor)
                self.assertFalse(result.direct_fallback)
        probe.assert_not_called()

    def test_invalid_path_syntax_is_rejected_before_any_filesystem_call(self):
        paths = ('', None, 'TV//a.mpg', '/TV/a.mpg', '../a.mpg', 'TV/./a.mpg', 'TV/../a.mpg',
                 'TV/%2e%2E/a.mpg', 'TV/%252e%252e/a.mpg', 'TV/a%2Fb.mpg', 'TV/a%5Cb.mpg',
                 'TV/a%00.mpg', 'TV/\\outside.mpg', r'\\server\share\a.mpg', 'C:/a.mpg',
                 'https://server/a.mpg', 'TV/a.mpg?foo=.mpg', 'TV/a.mpg#x.mpg', 'TV/x:y.mpg',
                 'TV/a.mpg|option=.mpg', 'TV/a;option.mpg', 'TV/a\x00.mpg', 'TV/a\x7f.mpg',
                 'TV/a\u202e.mpg', 'TV/a\ud800.mpg', 'TV/playlist.m3u', 'TV/file.strm')
        roots = ('relative/root', '/', '//host/share', 'special://home', 'nfs://host/share',
                 'smb://user:password@host/share', 'C:/mount', '/mnt/../outside', '/mnt/%2e%2e')
        with patch.object(recording_files, '_mounted_file') as resolve:
            for path in paths:
                with self.subTest(path=path):
                    self.assertIsNone(recording_files.probe_recording(str(self.root), path, lambda: False))
            for root in roots:
                with self.subTest(root=root):
                    self.assertIsNone(recording_files.probe_recording(root, self.PATH, lambda: False))
        resolve.assert_not_called()

    def test_local_containment_regular_file_and_read_access(self):
        outside = self.workspace / 'recordings-sibling'
        outside.mkdir()
        (outside / 'outside.mpg').touch()
        (self.root / 'TV' / 'alias').symlink_to(outside, target_is_directory=True)
        (self.root / 'link.mpg').symlink_to(outside / 'outside.mpg')
        (self.root / 'folder.mpg').mkdir()
        for path in ('TV/alias/outside.mpg', 'link.mpg', 'folder.mpg'):
            with self.subTest(path=path):
                self.assertIsNone(recording_files.probe_recording(str(self.root), path, lambda: False))
        with patch.object(recording_files.os, 'access', return_value=False):
            self.assertIsNone(recording_files.probe_recording(str(self.root), self.PATH, lambda: False))

    def test_blocked_mount_does_not_hold_worker_or_publish_a_late_direct_result(self):
        worker, requests = self.worker_with(dict(FILE, Path=self.PATH))
        entered, release = Event(), Event()

        def blocked(*args):
            self.assertEqual(len(requests[0]), 4)
            entered.set()
            release.wait(2)
            return str(self.video)

        with patch.object(recording_files, '_mounted_file', side_effect=blocked) as probe, \
                patch.object(recording_files, '_PROBE_SECONDS', .15):
            try:
                worker.submit(selection(), 'timeout', recordings_root=str(self.root))
                self.assertTrue(entered.wait(2))
                self.assert_stream(self.result_from(worker), notified=True)
                worker.submit(selection(), 'busy', recordings_root=str(self.root))
                self.assert_stream(self.result_from(worker), notified=True)
                worker.submit(selection(), 'streaming')
                self.assert_stream(self.result_from(worker), notified=False)
                probe.assert_called_once()
            finally:
                release.set()
                self.assertTrue(recording_files._PROBE_SLOT.acquire(timeout=2))
                recording_files._PROBE_SLOT.release()
        self.assertIsNone(worker.poll())

    def test_cancel_during_mount_suppresses_direct_and_fallback(self):
        worker, _ = self.worker_with(dict(FILE, Path=self.PATH))
        entered, release = Event(), Event()

        def blocked(*args):
            entered.set()
            release.wait(2)
            return str(self.video)

        with patch.object(recording_files, '_mounted_file', side_effect=blocked):
            try:
                worker.submit(selection(), 'cancelled', recordings_root=str(self.root))
                self.assertTrue(entered.wait(2))
                worker.cancel()
                worker.submit(selection(), 'next-stream')
                result = self.result_from(worker)
                self.assertEqual(result.attempt, 'next-stream')
                self.assert_stream(result, notified=False)
            finally:
                release.set()
                self.assertTrue(recording_files._PROBE_SLOT.acquire(timeout=2))
                recording_files._PROBE_SLOT.release()
        self.assertIsNone(worker.poll())
