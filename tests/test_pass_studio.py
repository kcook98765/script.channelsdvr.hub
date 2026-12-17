"""The local preview never needs a transport or a write admission decision."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree as ET

from channels_dvr.live_loader import LoadResult
from channels_dvr.live_session import LiveDataSession
from channels_dvr.metadata_models import MetadataBatch, guide_window, public_channels
from channels_dvr.metadata_repository import DevelopmentSnapshot
from channels_dvr.normalization import DataState
from channels_dvr.pass_studio import MAX_AIRINGS, MAX_PREVIEW_ROWS, LoadedGuide, PassForm

NOW = 2_000_000
NAMESPACE = 'pass-studio-test'
BUILD = '2026.10.24.0621'


def lineup(channel='28.1', source='fixture-ant'):
    return dict(id='fixture-station', source_id=source, number=channel, name='[COLOR]Fixture TV',
                station_id='fixture-epg', hidden=False, favorited=False)


def airing(program, title, offset, **facts):
    return dict(ProgramID=program, Title=title, Time=NOW + offset, Duration=1800, **facts)


def station(airings, source='fixture-ant'):
    return dict(Channel=dict(DeviceID=source, ChannelID='fixture-station', Station='fixture-epg'), Airings=airings)


def snapshot():
    channels = public_channels([lineup(), lineup('29.1', 'fixture-backup')], NAMESPACE)
    raw = [
        station([
            airing('old', 'Fixture games', 10, TeamIDs=['fixture-team'], SeriesID='SH-FIXTURE', Tags=[]),
            airing('new', 'Fixture games', 30, TeamIDs=['fixture-team'], SeriesID='SH-FIXTURE', Tags=['New']),
            airing('foreign', 'Fixture games', 60, TeamIDs=['other'], SeriesID='SH-OTHER', Tags=['New']),
            airing('past', 'Fixture games', 0, TeamIDs=['fixture-team'], SeriesID='SH-FIXTURE', Tags=['New']),
        ]),
        station([airing('rerun', 'Fixture games', 45, TeamIDs=['fixture-team'], SeriesID='SH-FIXTURE', Tags=[])],
                'fixture-backup')
    ]
    return channels, guide_window(raw, channels.items, NAMESPACE, NOW, require_station=True)


def origin(channels, events):
    return SimpleNamespace(horizon=(NOW, NOW + 1800), events=events, channels=channels)


class LoadedPreviewTests(unittest.TestCase):
    def test_episode_channel_and_title_changes_use_exact_upcoming_data(self):
        channels, events = snapshot()
        guide = LoadedGuide.capture(origin(channels.items, events.items), NOW + 1)
        picker = guide.picker()
        match = PassForm('advanced', 'trial', match='Fixture games', new_only=False)

        def result(draft):
            preview = guide.preview(draft, picker)
            self.assertEqual(preview.state, 'ready')
            return preview.total, tuple(row.event.id for row in preview.rows)

        self.assertEqual(result(match), (4, ('old', 'new', 'rerun', 'foreign')))
        self.assertEqual(result(match.change('episodes', True)), (2, ('new', 'foreign')))
        self.assertEqual(result(match.change('channel', '29.1')), (1, ('rerun',)))
        self.assertEqual(result(match.change('channel', '29.1').change('episodes', True)), (0, ()))
        self.assertEqual(result(match.change('match', 'fixture games')), (0, ()))
        self.assertEqual(guide.preview(match.change('channel', '30.1'), picker).state, 'channel_unknown')

    def test_provider_ids_are_exact_and_missing_fields_are_unknown(self):
        channels, events = snapshot()
        guide = LoadedGuide.capture(origin(channels.items, events.items), NOW + 1)
        for family, match in [('team', 'fixture-team'), ('series', 'SH-FIXTURE')]:
            with self.subTest(family=family):
                form = PassForm(family, 'edit', match=match)
                preview = guide.preview(form, guide.picker())
                self.assertEqual(tuple(row.event.id for row in preview.rows), ('new',))
        station_row = station([airing('missing', 'Fixture games', 90, TeamIDs=[305], Tags=['New', ''])])
        parsed = guide_window([station_row], channels.items, NAMESPACE, NOW)
        guide = LoadedGuide.capture(origin(channels.items, parsed.items), NOW)
        for family, match in [('team', 'Fixture games'), ('series', 'Fixture games'), ('advanced', 'Fixture games')]:
            with self.subTest(family=family):
                form = PassForm(family, 'edit', match=match)
                preview = guide.preview(form, guide.picker())
                self.assertEqual((preview.state, preview.total, preview.rows), ('facts_unknown', 0, ()))
        exact_title = PassForm('advanced', 'create', match='Fixture games', new_only=False)
        self.assertEqual(guide.preview(exact_title, guide.picker()).total, 1)

    def test_partial_conflicting_and_empty_data_cannot_inflate_coverage(self):
        channels, events = snapshot()
        sample = origin(channels.items, events.items)
        guide = LoadedGuide.capture(sample, NOW, partial=True)
        form = PassForm('advanced', 'edit', match='Unlisted')
        self.assertEqual(guide.preview(form, guide.picker()).state, 'partial')
        guide = LoadedGuide.capture(origin(channels.items, ()), NOW)
        self.assertEqual(guide.preview(form, guide.picker()).state, 'unavailable')
        self.assertEqual(LoadedGuide('loading').preview(form, {}).state, 'loading')
        self.assertEqual(LoadedGuide.capture(sample, NOW + 1800).preview(form, {}).state, 'unavailable')
        duplicate_number = replace(channels.items[-1], number=channels.items[0].number)
        guide = LoadedGuide.capture(origin((channels.items[0], duplicate_number), events.items), NOW)
        self.assertEqual(guide.preview(replace(form, channel='28.1'), guide.picker()).state, 'channel_unknown')
        duplicate = [airing('conflict', 'Fixture games', 10, Tags=tags) for tags in ([], ['New'])]
        batch = guide_window([station(duplicate)], channels.items, NAMESPACE, NOW)
        self.assertEqual(batch.state, DataState.READY)
        self.assertIsNone(batch.items[0].facts.pass_match.tags)
        guide = LoadedGuide.capture(origin(channels.items, batch.items), NOW)
        self.assertEqual(guide.preview(replace(form, match='Fixture games'), guide.picker()).state, 'facts_unknown')

    def test_preview_has_separate_scan_and_render_limits(self):
        channels, events = snapshot()
        seed = events.items[0]
        source = tuple(replace(seed, id=str(i), start=NOW + i % 1200) for i in range(MAX_AIRINGS + 1))
        guide = LoadedGuide.capture(origin(channels.items, source), NOW)
        form = PassForm('advanced', 'create', match=seed.title, new_only=False)
        result = guide.preview(form, guide.picker())
        self.assertEqual((result.state, result.total, len(result.rows)), ('partial', MAX_AIRINGS, MAX_PREVIEW_ROWS))
        self.assertEqual([row.event.start for row in result.rows], sorted(row.event.start for row in result.rows))

    def test_snapshot_requires_current_coherent_catalog_and_guide(self):
        channels, events = snapshot()
        now = [NOW + 1]
        session = LiveDataSession(NAMESPACE, BUILD, clock=lambda: now[0])
        self.assertEqual(session.pass_guide_snapshot(now[0]).state, 'unavailable')
        session.begin(1, NOW, guide_windows=1)
        self.assertEqual(session.pass_guide_snapshot(now[0]).state, 'loading')
        empty = MetadataBatch((), DataState.EMPTY)
        loaded = DevelopmentSnapshot(NAMESPACE, BUILD, NOW, (NOW, NOW + 1800),
                                    channels, events, empty, empty)
        self.assertTrue(session.apply(LoadResult(1, NOW, 1, loaded, None, 5)))
        guide = session.pass_guide_snapshot(now[0])
        self.assertEqual(guide.state, 'ready')
        session.begin(2, NOW, guide_windows=1)
        self.assertTrue(session.apply(LoadResult(2, NOW, 1, None, 'worker_error', 1)))
        self.assertEqual(session.pass_guide_snapshot(now[0]).state, 'unavailable')
        self.assertGreater(len(guide.airings), 0)


class PassFormTests(unittest.TestCase):
    def test_writable_fields_and_read_only_fields_are_closed(self):
        create = PassForm('advanced', 'create')
        self.assertEqual(create.fields[0], 'match')
        candidate = create.change('match', 'Title')
        self.assertEqual(candidate.effective_name, 'Title')
        self.assertTrue(create.accepts(candidate))
        team = PassForm('team', 'create', 'Fixture Team', 'fixture-team', team_locked=True)
        self.assertTrue(team.accepts(team))
        self.assertFalse(team.accepts(replace(team, match='injected-team')))
        self.assertEqual(team.change('match', 'injected-team'), team)
        edit = PassForm.scope('advanced', {'Name': 'Saved', 'EQ': {'Title': 'Old', 'Channel': '28.1', 'Tags': 'New'}})
        self.assertEqual(edit.fields, ('match',))
        self.assertFalse(edit.accepts(edit))
        self.assertTrue(edit.accepts(edit.change('match', 'New title')))
        for change in (dict(name='Other'), dict(new_only=False), dict(channel='29.1'), dict(mode='create')):
            self.assertFalse(edit.accepts(replace(edit, match='New title', **change)))
        self.assertFalse(create.accepts(PassForm('advanced', 'trial', match='Title')))

SKIN = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub/resources/skins/Default'
STYLE = {'textcolor', 'focusedcolor', 'disabledcolor', 'texture', 'texturefocus',
         'texturenofocus', 'texturesliderbar', 'textureslidernib', 'textureslidernibfocus'}


class PassThemeTests(unittest.TestCase):
    def test_workspace_preview_reaches_only_the_available_footer_action(self):
        skins = (Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub' /
                 'resources' / 'skins' / 'Default' / '1080i')
        for name in ('PassWorkspace.xml', 'PassWorkspaceContrast.xml'):
            with self.subTest(skin=name):
                controls = ET.parse(skins / name).getroot().find('controls')
                self.assertEqual(controls.findtext("./control[@id='104']/onright"), '120')
                preview = controls.find("./control[@id='120']")
                self.assertEqual([(link.get('condition'), link.text) for link in preview.findall('ondown')],
                                 [('Control.IsEnabled(110)', '110'), ('!Control.IsEnabled(110)', '111')])
                self.assertEqual(controls.findtext("./control[@id='110']/onup"), '120')

    def test_workspace_can_leave_options_when_only_one_rule_row_is_visible(self):
        for name in ('PassWorkspace.xml', 'PassWorkspaceContrast.xml'):
            with self.subTest(layout=name):
                skin = ET.parse(SKIN / '1080i' / name)

                def link(control, direction, condition):
                    return skin.find(f"./controls/control[@id='{control}']/on{direction}"
                                     f"[@condition='{condition}']").text

                self.assertEqual(link(100, 'down', '!Control.IsVisible(101)'), '111')
                self.assertEqual(link(111, 'up', '!Control.IsVisible(106)'), '100')
                self.assertEqual(link(111, 'up', 'Control.IsVisible(106)'), '106')

    def test_high_contrast_preserves_control_layout_and_routes(self):
        def structure(path):
            node = ET.parse(path).getroot()
            for child in node.iter():
                if child.tag in STYLE:
                    child.text = ''
            return ET.tostring(node)
        for name in ('PassStudio', 'PassWorkspace'):
            with self.subTest(name=name):
                contrast = SKIN / '1080i' / (name + 'Contrast.xml')
                self.assertEqual(structure(contrast), structure(SKIN / '1080i' / (name + '.xml')))
                for child in ET.parse(contrast).getroot().iter():
                    if child.tag in STYLE and (child.text or '').endswith('.png'):
                        self.assertTrue((SKIN / 'media' / child.text).is_file(), child.text)
                        self.assertFalse(child.text.startswith('purple-'), child.text)
