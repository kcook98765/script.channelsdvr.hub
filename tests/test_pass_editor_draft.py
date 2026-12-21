import json
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from channels_dvr.metadata_http import MetadataError
from channels_dvr.pass_editor_draft import FIELDS, PassDraft, operator_label_key
from channels_dvr.pass_http import ChannelsPassClient, conditions
from channels_dvr.pass_preview import PreviewError, draft_preview_text
from channels_dvr.series_models import SeriesContractError
from channels_dvr.ui_text import FALLBACK
from test_metadata_http import FakeClock, FakeOpener, FakeResponse, SlowResponse, status_response


class DraftDispatchTests(TestCase):
    def model(self, config, current):
        from channels_dvr.pass_studio import LoadedGuide
        from channels_dvr.pass_workspace_ui import PassWorkspace
        from test_pass_studio import NOW, origin, snapshot
        w = SimpleNamespace(t=lambda key, **kwargs: key, strings=FALLBACK,
                            time_display=SimpleNamespace(stamp=str))
        channels, events = snapshot()
        guide = LoadedGuide.capture(origin(channels.items, events.items), NOW + 1)
        model = PassWorkspace(Mock(), w, Mock(), config, current, guide=guide)
        model.paint_preview = Mock()
        model.draft = PassDraft.read({'EQ': {'Title': 'Fixture games'}})
        return model

    def test_stale_workspace_never_uses_the_prior_guide(self):
        model = self.model(object(), lambda: False)
        model.guide = Mock()
        model.preview()
        model.guide.preview.assert_not_called()
        self.assertEqual(model.status, 'pass_draft_preview_stale')

    def test_loaded_guide_estimates_exact_and_literal_title_with_scope(self):
        model = self.model(object(), lambda: True)
        model.preview()
        self.assertEqual(len(model.matches), 4)
        self.assertIn('pass_workspace_local_scope', model.status)
        model.draft = PassDraft.read({'IN': {'Title': 'fixture'}, 'EQ': {'Tags': 'New', 'Channel': '28.1'}})
        model.preview()
        self.assertEqual(len(model.matches), 2)

    def test_unsupported_conditions_do_not_silently_drop_prerequisites(self):
        model = self.model(object(), lambda: True)
        model.draft = PassDraft.read({'IN': {'Title': 'Fixture'}, 'NE': {'Title': 'Other show'}})
        model.preview()
        self.assertEqual(model.status, 'pass_workspace_local_unsupported')
        self.assertFalse(model.matches)
        model.draft = PassDraft.read({'IN': {'Title': ['Fixture', 'Other show']}})
        model.preview()
        self.assertEqual(model.status, 'pass_workspace_local_unsupported')
        self.assertFalse(model.matches)

    def test_connection_change_before_results_suppresses_local_matches(self):
        replies = iter((True, False))
        model = self.model(object(), lambda: next(replies))
        model.preview()
        self.assertEqual(model.status, 'pass_draft_preview_stale')
        self.assertFalse(model.matches)

    def test_connection_change_clears_previously_displayed_results_even_when_idle(self):
        model = self.model(object(), lambda: False)
        model.matches = (('Old source', 'Fixture'),)
        model.tick()
        self.assertFalse(model.matches)
        self.assertEqual(model.status, 'pass_draft_preview_stale')
        model.paint_preview.assert_called_once()

    def test_apply_over_limit_keeps_workspace_and_previous_draft(self):
        model = self.model(None, lambda: True)
        model.initialize()
        model.section = 'rules'
        before = model.draft
        model.set_notice = Mock()
        model.value = 'A valid input that would exceed remaining aggregate capacity'
        with patch.object(PassDraft, 'condition', side_effect=SeriesContractError()):
            model.click(104)
        model.set_notice.assert_called_once_with('pass_draft_bad')
        self.assertFalse(model.finished)
        self.assertIs(model.draft, before)

class PassDraftTests(TestCase):
    def test_one_mutation_preserves_every_other_field_and_value_shape(self):
        source = {'ID': '8', 'EQ': {'TeamIDs': 'T2', 'CustomUnknown': [1, None]},
                  'GT': None, 'KeepOnly': 'weird-future', 'KeepNum': 99, 'UnknownField': {'k': True}}
        draft = PassDraft.read(source)
        edited = draft.condition('IN', 'Time', ['Friday 8:00pm', 'Saturday 6:30pm'])
        self.assertEqual(draft.payload(), source)
        self.assertEqual(edited.payload(), {**source, 'IN': {'Time': ['Friday 8:00pm', 'Saturday 6:30pm']}})
        self.assertEqual(edited.options(Name='New name').payload(), {**edited.payload(), 'Name': 'New name'})

    def test_no_coercion_of_numeric_web_conditions_or_false_zero(self):
        draft = PassDraft.read({'EQ': {}})
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'EpisodeNumber', '2')
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'SeasonNumber', False)
        self.assertTrue(draft.condition('EQ', 'SeasonNumber', 0).has_condition())
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'Time', 'Friday 8:00pm')
        self.assertEqual(draft.condition('LT', 'Duration', '3600').payload()['LT']['Duration'], '3600')
        self.assertEqual(len(FIELDS), 17)

    def test_retention_padding_and_empty_rule(self):
        draft = PassDraft.read({'EQ': {'Tags': 'New'}, 'NE': None})
        self.assertFalse(draft.condition('EQ', 'Tags', None).has_condition())
        self.assertIs(draft.condition('NE', 'Tags', None), draft)
        self.assertTrue(draft.has_condition())
        with self.assertRaises(ValueError):
            draft.options(KeepOnly='last', KeepNum=0)
        with self.assertRaises(ValueError):
            draft.options(Limit=False)
        configured = draft.options(KeepOnly='unwatched', KeepNum=5, PaddingStart=-300,
                                   PaddingEnd=900, Rerecord=True, Limit=50).payload()
        self.assertEqual((configured['PaddingStart'], configured['PaddingEnd']), (-300, 900))

class NativeRuleVocabularyTests(TestCase):
    def test_native_comparison_labels_follow_field_type(self):
        self.assertEqual(operator_label_key('Title', 'IN'), 'pass_rule_contains')
        self.assertEqual(operator_label_key('Genres', 'IN'), 'pass_rule_any_of')
        self.assertEqual(operator_label_key('Cast', 'NI'), 'pass_rule_none_of')
        self.assertEqual(operator_label_key('OriginalDate', 'GT'), 'pass_rule_after')
        self.assertEqual(operator_label_key('Time', 'IN'), 'pass_rule_contains')
        with self.assertRaises(ValueError):
            operator_label_key('Title', 'REGEX')

    def test_web_positive_rule_requirement_does_not_grant_write_authority(self):
        draft = PassDraft.read({'Name': 'Local review', 'NI': {'Title': 'Unwanted'}})
        self.assertFalse(draft.has_positive_condition())
        self.assertTrue(draft.condition('IN', 'Title', ['Copper']).has_positive_condition())
        self.assertTrue(PassDraft.read({'EQ': {'Title': 'Copper Road'}}).has_positive_condition())
        self.assertFalse(PassDraft.read({'EQ': {'Unknown': 'value'}}).has_positive_condition())

    def test_native_field_operator_table_and_value_shapes(self):
        text = {'EQ', 'NE', 'IN', 'NI'}
        ordered = {'EQ', 'NE', 'GT', 'LT'}
        expected = {
            'SeriesID': text, 'TeamIDs': text, 'Title': text, 'EpisodeTitle': text,
            'EventTitle': text, 'Tags': text, 'Categories': text, 'Genres': text,
            'Directors': text, 'Summary': text, 'Cast': text, 'Time': {'IN', 'NI'},
            'Duration': ordered, 'OriginalDate': ordered, 'EpisodeNumber': ordered,
            'Channel': text | ordered, 'SeasonNumber': text | ordered,
        }
        self.assertEqual({key: set(ops) for key, ops in FIELDS.items()}, expected)
        for field, supported in expected.items():
            for op in text | ordered:
                value = (['7', '9'] if op in ('IN', 'NI') else
                         0 if field in ('SeasonNumber', 'EpisodeNumber') else '7')
                with self.subTest(field=field, op=op):
                    draft = PassDraft.read({op: {field: value}})
                    if op in supported:
                        self.assertEqual(draft.preview_conditions(), draft.payload())
                    else:
                        with self.assertRaises(ValueError):
                            draft.preview_conditions()


class NativeDraftPreviewTests(TestCase):
    def client(self, *responses, **kwargs):
        opener = FakeOpener(status_response('2026.12.10.1340'), *responses)
        client = ChannelsPassClient('http://192.0.2.50:8089', namespace='preview-test',
                                    expected_version='2026.08.07.0346', opener=opener, **kwargs)
        return client, opener

    def test_preview_sends_exact_combined_map_and_keeps_all_draft_options(self):
        rule = dict(EQ={'Title': 'Copper Road', 'Tags': 'New', 'SeasonNumber': 0},
                    NE={'Channel': '9.1'}, GT={'OriginalDate': '2026-12-01'}, LT={'Duration': '3600'},
                    IN={'Title': '^Copper$', 'Genres': ['Drama'], 'Time': ['Friday 8:00pm', 'Saturday 6:30pm']},
                    NI={'Cast': ['Actor A', 'Actor B'], 'Title': ' Copper '})
        original = dict(rule, ID='draft-id', Name='Local only', PaddingStart=-300, PaddingEnd=900,
                        KeepOnly='last', KeepNum=5, Limit=10, Rerecord=True, Paused=True)
        draft = PassDraft.read(original)
        client, opener = self.client(FakeResponse(), request_budget=2)
        with self.assertRaisesRegex(MetadataError, 'identity_not_verified'):
            client.preview_draft(draft)
        self.assertEqual(opener.calls, [])
        client.verify_status()
        self.assertEqual(client.preview_draft(draft), [])
        self.assertEqual([(req.method, req.selector) for req, _ in opener.calls],
                         [('GET', '/status'), ('POST', '/dvr/rules/test')])
        self.assertEqual(json.loads(opener.calls[1][0].data), rule)
        self.assertEqual(draft.payload(), original)
        with self.assertRaisesRegex(MetadataError, 'request_budget'):
            client.preview('SH-OTHER')
        self.assertEqual(len(opener.calls), 2)

    def test_empty_null_and_absent_operator_maps_are_preserved(self):
        rule = {'EQ': {'Channel': '7.2'}, 'NE': None, 'IN': {}}
        self.assertEqual(PassDraft.read(rule).preview_conditions(), rule)

    def test_invalid_or_oversize_rules_never_send_a_partial_matcher_request(self):
        client, opener = self.client()
        client.verify_status()
        bad = ({'REGEX': {'Title': '.'}}, {'UnknownField': True}, {'GT': []},
               {'LT': {'Tags': 'New'}}, {'EQ': {'Title': None}}, {'EQ': {'EpisodeNumber': False}},
               {'EQ': {'SeasonNumber': '0'}}, {'GT': {'Duration': 3600}}, {'NI': {'Genres': []}},
               {'IN': {'Title': ['one', ' ']}}, {'IN': {'Title': ['one'] * 17}},
               {'IN': {'Title': 'x' * 513}}, {'IN': {'Title': 'a\nb'}})
        drafts = [PassDraft.read({'NE': {'Channel': '4'}, **extra}) for extra in bad]
        drafts.extend((PassDraft.read({'EQ': {}, 'IN': None}),
                       PassDraft('{"EQ":{"Title":"a"},"EQ":{"Title":"b"}}')))
        for draft in drafts:
            with self.subTest(draft=draft.payload()), self.assertRaisesRegex(MetadataError, 'invalid_argument'):
                client.preview_draft(draft)
        with self.assertRaisesRegex(MetadataError, 'invalid_argument'):
            client.preview_draft({'EQ': {'Title': 'a'}})
        with self.assertRaises(SeriesContractError):
            PassDraft.read({'IN': {key: ['x' * 512] * 16 for key in FIELDS if 'IN' in FIELDS[key]}})
        self.assertEqual([request.selector for request, _ in opener.calls], ['/status'])

    def test_existing_series_preview_wire_and_read_bounds(self):
        client, opener = self.client(FakeResponse(), request_budget=2)
        client.verify_status()
        client.preview('SH-OLD')
        self.assertEqual(opener.calls[1][0].data, json.dumps(conditions('SH-OLD')).encode('ascii'))

        client, opener = self.client(FakeResponse(b'x' * 1025), max_bytes=1024)
        client.verify_status()
        draft = PassDraft.read({'IN': {'Title': 'Copper'}})
        with self.assertRaisesRegex(MetadataError, 'response_too_large'):
            client.preview_draft(draft)
        with self.assertRaisesRegex(MetadataError, 'request_budget'):
            client.preview_draft(draft)
        self.assertEqual(len(opener.calls), 2)

        clock = FakeClock()
        slow = SlowResponse(b'[]', clock)
        client, _ = self.client(slow, timeout=1)
        with patch('channels_dvr.pass_http.time.monotonic', clock.monotonic):
            client.verify_status()
            with self.assertRaisesRegex(MetadataError, 'response_timeout'):
                client.preview_draft(draft)
        self.assertTrue(slow.closed)

    def test_unqualified_dvr_cannot_receive_a_draft(self):
        opener = FakeOpener(status_response('2026.08.06.0000'))
        client = ChannelsPassClient('http://192.0.2.50:8089', namespace='preview-test',
                                    expected_version='2026.08.07.0346', opener=opener)
        with self.assertRaisesRegex(MetadataError, 'identity_mismatch'):
            client.verify_status()
        with self.assertRaisesRegex(MetadataError, 'identity_not_verified'):
            client.preview_draft(PassDraft.read({'EQ': {'Title': 'Copper Road'}}))
        self.assertEqual([req.selector for req, _ in opener.calls], ['/status'])

    def test_preview_uses_native_times_dates_and_channels_with_bounded_display(self):
        def present(rows):
            return draft_preview_text(rows, 50, FALLBACK, lambda n: f'time-{n}')

        airing = dict(Title='[B]Copper[/B]', Time=100, Duration=30, OriginalDate='2026-12-10',
                      Channels=['4.1', '4.2'], Channel='7.2')
        body = present([{**airing, 'Time': 200}, airing])
        self.assertIn('Showing 2 of 2', body)
        self.assertLess(body.index('time-100'), body.index('time-200'))
        self.assertIn('time-100 – time-130', body)
        self.assertIn('4.1, 4.2, 7.2', body)
        self.assertIn('2026-12-10', body)
        self.assertNotIn('[B]', body)
        self.assertNotIn('Incomplete preview', body)
        self.assertIn('Incomplete preview', present([dict(Title='Missing details', Time=100)]))
        self.assertIn('Incomplete preview', present([{**airing, 'Channels': [str(i) for i in range(17)]}]))
        capped = present([airing] * 25)
        self.assertIn('Showing 24 of 25', capped)
        self.assertEqual(capped.count('Airtime'), 24)
        self.assertIn('Incomplete preview', capped)
        self.assertIn('returned no matches', present([]))
        for invalid in (None, {'matches': []}, [airing, {'error': 'private'}], [airing] * 1001,
                        [{**airing, 'Time': True}], [{**airing, 'Channels': ['4.1', 80]}]):
            with self.assertRaises(PreviewError):
                present(invalid)
