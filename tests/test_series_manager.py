"""General manager lifecycle/transport/storage/owner tests; no SDK or backend."""
import base64
from copy import deepcopy
from email.message import Message
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.dvr_ui import DvrUI
from channels_dvr.newbuild_compatibility import profile_binding
from channels_dvr.operation_storage import OperationStore, Scope, StorageError
from channels_dvr.series_manager_models import (GeneralSeriesPlan, ManagerError, ManagerView,
    ScopedCreatePlan, rule_rows, associated_inactive)
from channels_dvr.pass_write_permissions import CHANGE, CREATE
from channels_dvr.series_manager_store import SeriesManagerStore, consume_dispatch, decode, encode, MAX_BYTES
from channels_dvr.series_manager_commands import SeriesManagerCommands
from channels_dvr.series_manager_worker import SeriesManagerWorker
from channels_dvr.series_manager_reconciliation import successor
from channels_dvr.series_manager_ui import SeriesManagerUI
from channels_dvr.series_http import SeriesHTTP
from channels_dvr.series_models import RuleSnapshot, RuleRef, SeriesContractError
from channels_dvr.series_contracts import rename_payload
from channels_dvr.ui_text import FALLBACK, IDS, capture
from channels_dvr.ui_navigation import LABELS

class SeriesTimeDisplayTests(unittest.TestCase):
    def test_episode_receipt_formats_wall_time_without_treating_duration_as_time(self):
        from channels_dvr.series_manager_presentation import episode_details, episode_label
        from datetime import datetime, timezone

        record = {'Title': 'Fixture', 'Time': 1793000000, 'Duration': 3600}
        row = SimpleNamespace(index=0, payload=lambda: record)
        def user_time(stamp):
            return datetime.fromtimestamp(stamp, timezone.utc).strftime('%I:%M %p')
        observed = record['Time'] - 60
        self.assertIn(user_time(record['Time']), episode_label(row, FALLBACK, user_time))
        details = episode_details(row, observed, FALLBACK, user_time)
        for moment in (record['Time'], record['Time']+record['Duration'], observed):
            self.assertIn(user_time(moment), details)
        self.assertIn('3600', details)
        self.assertNotIn('UTC', details)
        self.assertEqual(row.payload(), {'Title': 'Fixture', 'Time': 1793000000, 'Duration': 3600})


CONFIG = DevelopmentConfig('http://192.0.2.20:8089')
BINDING = profile_binding(CONFIG.origin, CONFIG.namespace, CONFIG.expected_version)
NOW = 1793000000


def full(key='rule-A', **updates):
    return dict(ID=key, **GeneralSeriesPlan('SH000001', 'Provider title').body(),
                Paused=False, NumJobs=0, Priority=0, UpdatedAt=1,
                **updates)


def sparse(value):
    return {k: deepcopy(v) for k, v in value.items()
            if k not in {'NE', 'GT', 'LT', 'IN', 'NI', 'NumJobs', 'Priority'}}


def visible(job):
    return dict(id=job['ID'], start_time=job['Time'], end_time=job['Time'] + job['Duration'])


class FakeBackend:
    def __init__(self):
        self.rows = [full()]
        self.internal = []
        self.public = []
        self.preview = []
        self.lineup = ['qualified-catalog-double']
        self.scopes = []
        self.teams = []
        self.writes = []
        self.store = None
        self.on_write = None
        self.on_jobs = None
        self.fail_reply = False
        self.actual = '2026.10.24.0621'

    def client(self, config):
        backend = self
        class Client:
            binding = BINDING
            namespace = config.namespace
            def verify_status(self): return backend.actual
            def rules(self): return deepcopy(backend.rows)
            def jobs(self):
                if backend.on_jobs:
                    backend.on_jobs()
                return deepcopy(backend.internal)
            def public_jobs(self): return deepcopy(backend.public)
            def rule_detail(self, key): return deepcopy(next((r for r in backend.rows if r['ID'] == key), None))
            def public_channels(self): return deepcopy(backend.lineup)
            def guide_window(self, start): return ['qualified-guide-double', start]
            def preview(self, plan): return deepcopy(backend.preview)
            def team_groups(self, query): return deepcopy(backend.teams)
            def preview_scope(self, body):
                backend.scopes.append(deepcopy(body['EQ']))
                return deepcopy(backend.preview)
            def mutate(self, proof, *, capture):
                root = OperationStore.inspect(backend.store.store._profile, Scope.SERIES)
                pending = decode(root.payload)
                entry = pending['history'][pending['pending']]
                assert entry['dispatched'] is True and entry['state'] == 'unknown'
                assert backend.store.store._db.in_transaction is False
                consume_dispatch(proof, self.binding)
                backend.writes.append(proof.operation)
                if proof.operation == 'create':
                    key = 'created-ID' if not any(r['ID']=='created-ID' for r in backend.rows) else 'created-ID-2'
                    row = dict(ID=key, **json.loads(proof.body), Paused=False,
                               NumJobs=len(backend.internal), Priority=0, UpdatedAt=2)
                    backend.rows.append(row)
                    reply = deepcopy(row)
                else:
                    row = next(r for r in backend.rows if r['ID'] == proof.identity)
                    if proof.operation == 'remove':
                        reply = sparse(row)
                        backend.rows.remove(row)
                        backend.internal = [j for j in backend.internal if j['RuleID'] != proof.identity]
                        backend.public = [visible(j) for j in backend.internal]
                    else:
                        if proof.operation == 'rename':
                            new = json.loads(proof.body)
                            assert set(new) == set(row)
                            assert all(new[k] == row[k] for k in row if k != 'Name')
                            row['Name'] = new['Name']
                        elif proof.operation == 'scope':
                            new = json.loads(proof.body)
                            assert set(new) == set(row) and all(new[k] == row[k] for k in row if k != 'EQ')
                            row.update(new)
                        elif proof.operation == 'padding':
                            new = json.loads(proof.body)
                            assert set(new) == set(row)
                            assert all(new[k] == row[k] for k in row if k not in ('PaddingStart', 'PaddingEnd'))
                            row.update(new)
                        else:
                            row['Paused'] = proof.operation == 'pause'
                        row['UpdatedAt'] += 1
                        reply = sparse(row)
                raw = json.dumps(reply).encode()
                wire = dict(raw_base64=base64.b64encode(raw).decode(), status=200,
                            complete=True, media='json', encoding='identity')
                capture(wire)
                capture(wire, reply['ID'])
                if backend.on_write:
                    backend.on_write()
                if backend.fail_reply:
                    raise ManagerError('network')
                return reply
        return Client()


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='series-manager-test-')
        self.store = SeriesManagerStore(self.temp.name, BINDING)
        self.store.open()
        self.backend = FakeBackend()
        self.backend.store = self.store
        self.now = NOW
        self.commands = SeriesManagerCommands(CONFIG, self.store, self.backend.client, clock=lambda: self.now)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def adopt(self):
        view = self.commands.details('rule-A')
        self.assertEqual(view.actions, ('adopt',))
        self.commands.execute('adopt', token=view.token, confirmed=True)

    def test_global_list_without_selected_event_or_optional_metadata(self):
        self.backend.rows += [dict(ID='advanced-ID', Name='Title', EQ={'Title': 'Title'}),
                              dict(ID='other-Series', EQ={'SeriesID': 'other'})]
        result = self.commands.list()
        self.assertEqual(len(result.rows), 3)
        self.assertEqual([r.supported for r in result.rows], [True, False, False])
        self.assertEqual(self.store.root['records'], [])
        self.assertEqual(self.backend.writes, [])

    def test_adoption_is_explicit_and_distinct_not_created(self):
        self.adopt()
        record = self.store.record('rule-A')
        self.assertEqual(record['provenance'], 'adopted')
        self.assertEqual(record['initial'], self.backend.rows[0])
        self.assertEqual(self.backend.writes, [])
        self.assertIsNone(self.store.root['pending'])

    def test_no_confirmation_consumes_plan(self):
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('adopt', token=view.token, confirmed=False)
        with self.assertRaises(ManagerError):
            self.commands.execute('adopt', token=view.token, confirmed=True)
        self.assertEqual(self.store.root['history'], [])

    def test_wrong_token_cannot_adopt_by_name_or_series(self):
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('adopt', token='wrong', confirmed=True)
        self.assertIsNone(self.store.record('rule-A'))

    def test_expired_and_clock_reversed_reviews_rejected(self):
        for age in (61, -1):
            view = self.commands.details('rule-A')
            self.now += age
            with self.assertRaises(ManagerError):
                self.commands.execute('adopt', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_full_unknown_preserving_name_pause_resume_remove_lifecycle(self):
        self.backend.rows[0]['FutureMetadata'] = {'significant': [None, False, 0, 'value']}
        self.adopt()
        for operation, values in [('rename', dict(name='New provider name')), ('pause', {}), ('resume', {}), ('remove', {})]:
            view = self.commands.details('rule-A')
            self.assertIn(operation, view.actions)
            self.commands.execute(operation, token=view.token, confirmed=True, **values)
        self.assertEqual(self.backend.writes, ['rename', 'pause', 'resume', 'remove'])
        self.assertTrue(self.store.record('rule-A')['removed'])
        self.assertEqual(self.store.record('rule-A')['initial']['Name'], 'Provider title')
        self.assertEqual(self.store.record('rule-A')['last']['FutureMetadata'], {'significant': [None, False, 0, 'value']})
        self.assertEqual(len(self.store.root['history']), 5)

    def test_padding_save_preserves_conditions_retention_and_unknown_fields(self):
        original = self.backend.rows[0]
        original.update(KeepOnly='last', KeepNum=3, PaddingStart=-60, Unknown=[None, False, 0])
        self.adopt()
        baseline = deepcopy(original)
        view = self.commands.details('rule-A')
        self.assertIn('padding', view.actions)
        self.commands.execute('padding', token=view.token, confirmed=True, padding={'PaddingEnd': -120})
        self.assertEqual(self.backend.rows[0], dict(baseline, UpdatedAt=baseline['UpdatedAt']+1, PaddingEnd=-120))
        self.assertEqual(self.backend.writes, ['padding'])
        self.assertIsNone(self.store.root['pending'])

    def test_scope_requires_preview_and_saves_only_previewed_fields(self):
        self.adopt()
        self.backend.lineup = [{'number':'28.1'}]
        before = deepcopy(self.backend.rows[0])
        initial = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('scope', token=initial.token, confirmed=True)
        initial = self.commands.details('rule-A')
        preview = self.commands.scope_preview(token=initial.token, new_only=True, channel='28.1')
        self.assertEqual(preview.scope, (True,'28.1',0))
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(self.backend.rows[0], before)
        self.commands.abort()
        with self.assertRaises(ManagerError):
            self.commands.execute('scope', token=preview.token, confirmed=True)
        initial = self.commands.details('rule-A')
        preview = self.commands.scope_preview(token=initial.token, new_only=True, channel='28.1')
        self.commands.execute('scope', token=preview.token, confirmed=True)
        expected = {**before['EQ'], 'Tags': 'New', 'Channel': '28.1'}
        self.assertEqual(self.backend.rows[0], dict(before, EQ=expected, UpdatedAt=before['UpdatedAt']+1))
        self.assertEqual(self.backend.writes, ['scope'])
        self.assertEqual(self.backend.scopes, [expected,expected])
        self.assertIsNone(self.store.root['pending'])
        self.assertIn('scope', self.commands.details('rule-A').actions)

    def test_team_picker_uses_only_exact_groups_and_rechecks_before_save(self):
        self.backend.teams = [
            {'ID':'programme','Name':'Seattle Seahawks'},
            {'ID':'TEAM-58','Name':'Seattle Seahawks'},
            {'ID':'TEAM-58','Name':'Seattle Seahawks'},
            {'ID':'TEAM-11','Name':'Conflicting A'},
            {'ID':'TEAM-11','Name':'Conflicting B'},
            {'ID':'TEAM-extra/else','Name':'Invalid'},
            {'ID':'TEAM-59','Name':'Seattle Seahawks'},
        ]
        first = self.commands.team_search(query='Seattle')
        self.assertEqual(first.teams, (('58','Seattle Seahawks'),('59','Seattle Seahawks')))
        before = deepcopy(self.backend.rows)
        values = dict(family='team',name='Seattle Seahawks',match='58',new_only=True,channel='')
        chosen = self.commands.prepare_scoped(**values,team_token=first.token)
        self.assertEqual(chosen.plan.body()['EQ'], {'TeamIDs':'58','Tags':'New'})
        self.assertEqual(self.backend.rows,before)
        self.backend.teams = self.backend.teams[-1:]
        with self.assertRaises(ManagerError):
            self.commands.execute('create', token=chosen.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_team_search_query_is_plain_bounded_and_url_has_one_named_route(self):
        from channels_dvr.series_http import search_suffix
        self.assertEqual(search_suffix("St. John's"), '?q=St.+John%27s&limit=24')
        for invalid in ("TeamID=x", "x&limit=99999", "x/../../a", "a"*81, ""):
            with self.assertRaises(ValueError):
                search_suffix(invalid)

    def test_create_team_and_advanced_require_exact_preview_and_keep_all(self):
        self.backend.lineup = [{'number':'28.1'}]
        for family, match, cond in (('team','5081','TeamIDs'),('advanced','Title fixture','Title')):
            options = dict(family=family, name=family, match=match, new_only=True, channel='28.1')
            review = self.commands.prepare_scoped(**options)
            self.assertEqual(review.preview, '0')
            self.assertEqual(review.plan.body()['EQ'], {cond:match, 'Tags':'New', 'Channel':'28.1'})
            self.assertEqual(review.plan.body()['KeepOnly'], '')
            self.assertEqual(review.plan.body()['KeepNum'], 0)
            previous = len(self.backend.writes)
            self.commands.abort()
            with self.assertRaises(ManagerError):
                self.commands.execute('create', token=review.token, confirmed=True)
            self.assertEqual(len(self.backend.writes), previous)
            review = self.commands.prepare_scoped(**options)
            self.commands.execute('create', token=review.token, confirmed=True)
            self.assertEqual(self.backend.rows[-1]['EQ'], {cond:match, 'Tags':'New', 'Channel':'28.1'})
            self.assertEqual(self.store.record(self.backend.rows[-1]['ID'])['provenance'], 'created')

    def test_custom_create_rejects_wrong_build_and_missing_channel(self):
        options = dict(family='advanced', name='Name', match='Exact title', new_only=False, channel='28.1')
        self.backend.actual = '2026.11.01.0000'
        with self.assertRaises(ManagerError):
            self.commands.prepare_scoped(**options)
        self.backend.actual = '2026.10.24.0621'
        self.backend.lineup = [{'number':'28.1', 'hidden':True}]
        with self.assertRaises(ManagerError):
            self.commands.prepare_scoped(**options)
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(self.backend.scopes, [])

    def test_december_build_scoped_create_and_edit(self):
        self.backend.actual = '2026.12.10.1340'
        self.backend.teams = [{'ID': 'TEAM-58', 'Name': 'Seattle Seahawks'}]
        self.backend.lineup = [{'number': '28.1'}]
        team = self.commands.team_search(query='Seattle')
        team_draft = self.commands.prepare_scoped(family='team', name='Team test', match='58',
                             new_only=False, channel='', team_token=team.token)
        self.commands.execute('create', token=team_draft.token, confirmed=True)
        team_rule = self.backend.rows[-1]
        details = self.commands.details(team_rule['ID'])
        team_edit = self.commands.scope_preview(token=details.token, new_only=True, channel='28.1')
        self.commands.execute('scope', token=team_edit.token, confirmed=True)
        self.assertEqual(self.backend.rows[-1]['EQ'], {'TeamIDs': '58', 'Tags': 'New', 'Channel': '28.1'})

        draft = self.commands.prepare_scoped(family='advanced', name='Test', match='Fixture A',
                            new_only=True, channel='28.1')
        self.commands.execute('create', token=draft.token, confirmed=True)
        rule = self.backend.rows[-1]
        details = self.commands.details(rule['ID'])
        edit = self.commands.scope_preview(token=details.token, title='Fixture B')
        self.commands.execute('scope', token=edit.token, confirmed=True)
        self.assertEqual(self.backend.rows[-1]['EQ'], {'Title': 'Fixture B', 'Tags': 'New', 'Channel': '28.1'})
        self.assertEqual(self.backend.writes, ['create', 'scope', 'create', 'scope'])

    def test_scoped_review_cannot_cross_even_two_admitted_builds(self):
        for changed in ('2026.10.24.0621', '2026.12.10.1341'):
            self.backend.actual = '2026.12.10.1340'
            draft = self.commands.prepare_scoped(family='advanced', name='Test', match='Exact title',
                                 new_only=False, channel='')
            self.backend.actual = changed
            with self.assertRaisesRegex(ManagerError, 'source'):
                self.commands.execute('create', token=draft.token, confirmed=True)
            self.assertEqual(self.backend.writes, [])

    def test_team_scope_preserves_team_identity_and_does_not_offer_other_writes(self):
        self.backend.rows[0]['EQ'] = {'TeamIDs': 'team-123', 'Tags':'New'}
        self.backend.lineup = [{'number': '28.1'}]
        self.adopt()
        before = deepcopy(self.backend.rows[0])
        details = self.commands.details('rule-A')
        self.assertEqual(details.actions, ('scope',))
        preview = self.commands.scope_preview(token=details.token, new_only=False, channel='28.1')
        self.assertEqual(preview.scope, (False,'28.1',0))
        self.assertEqual(self.backend.writes, [])
        self.commands.execute('scope', token=preview.token, confirmed=True)
        self.assertEqual(self.backend.rows[0], dict(before, UpdatedAt=2,
            EQ={'TeamIDs':'team-123','Channel':'28.1'}))
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('remove', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, ['scope'])

    def test_advanced_title_update_preserves_channel_tags_and_all_other_settings(self):
        self.backend.rows[0]['EQ'] = {'Title':'Test A','Channel':'28.1','Tags':'New'}
        self.backend.lineup = [{'number': '28.1'}]
        self.adopt()
        before = deepcopy(self.backend.rows[0])
        details = self.commands.details('rule-A')
        preview = self.commands.scope_preview(token=details.token, title='Test B')
        self.assertEqual(preview.scope, ('Test B',0))
        self.commands.abort()
        with self.assertRaises(ManagerError):
            self.commands.execute('scope', token=preview.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])
        details = self.commands.details('rule-A')
        preview = self.commands.scope_preview(token=details.token, title='Test B')
        self.commands.execute('scope', token=preview.token, confirmed=True)
        self.assertEqual(self.backend.rows[0], dict(before, UpdatedAt=2, EQ={**before['EQ'], 'Title': 'Test B'}))
        self.assertEqual(self.backend.writes, ['scope'])

    def test_team_and_advanced_edits_stay_closed_with_retention_or_unqualified_build(self):
        for condition in ({'TeamIDs':'team-123'},{'Title':'Test A'}):
            row = full()
            row.update(EQ=condition, KeepOnly='last', KeepNum=3)
            self.backend.rows = [row]
            self.assertEqual(self.commands.details('rule-A').actions, ())
            row.update(KeepOnly='',KeepNum=0)
            self.backend.actual = '2026.11.01.0000'
            self.assertEqual(self.commands.details('rule-A').actions, ())
            self.backend.actual = '2026.10.24.0621'
        self.assertEqual(self.backend.writes, [])

    def test_scope_blocks_ambiguous_channel_and_drift_between_preview_and_save(self):
        self.adopt()
        initial = self.commands.details('rule-A')
        self.backend.lineup = [{'number':'28.1'}]*2
        with self.assertRaises(ManagerError):
            self.commands.scope_preview(token=initial.token, new_only=True, channel='28.1')
        self.assertEqual(self.backend.scopes, [])
        self.backend.lineup.pop()
        initial = self.commands.details('rule-A')
        preview = self.commands.scope_preview(token=initial.token, new_only=True, channel='28.1')
        self.backend.rows[0]['KeepNum'] = 2
        with self.assertRaises(Exception):
            self.commands.execute('scope', token=preview.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_padding_rejects_noop_invalid_ranges_and_retention_before_intent(self):
        self.adopt()
        for draft in ({'PaddingEnd': self.backend.rows[0]['PaddingEnd']}, {'PaddingEnd': True},
                      {'PaddingEnd': -18001}, {'PaddingEnd': 18001}, {'KeepNum': 5}, {}):
            view = self.commands.details('rule-A')
            with self.assertRaises(ManagerError):
                self.commands.execute('padding', token=view.token, confirmed=True, padding=draft)
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(len(self.store.root['history']), 1)

    def test_unmanaged_update_blocked(self):
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('pause', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_external_edit_requires_fresh_details_and_explicit_reconsent(self):
        self.adopt()
        view = self.commands.details('rule-A')
        self.backend.rows[0]['Name'] = 'External edit'
        with self.assertRaises(Exception):
            self.commands.execute('pause', token=view.token, confirmed=True)
        view = self.commands.details('rule-A')
        self.assertEqual(view.actions, ('refresh_consent',))
        self.commands.execute('refresh_consent', token=view.token, confirmed=True)
        self.assertEqual(self.commands.details('rule-A').actions, ('rename', 'padding', 'pause', 'remove', 'scope'))
        self.assertEqual(self.store.record('rule-A')['initial']['Name'], 'Provider title')

    def test_source_actual_drift_blocks_before_intent(self):
        self.adopt()
        view = self.commands.details('rule-A')
        self.backend.actual = '2026.10.25.0621'
        with self.assertRaises(ManagerError):
            self.commands.execute('pause', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_missing_paused_readonly(self):
        self.backend.rows[0].pop('Paused')
        self.assertEqual(self.commands.details('rule-A').actions, ())

    def test_advanced_nonseries_conditions_readonly(self):
        for changed in ({'EQ': {'Title': 'same name', 'Genres':'Drama'}}, {'GT': {'Time': NOW}},
                        {'EQ': {'SeriesID': 'SH000001', 'ProgramID': 'specific'}}):
            row = full(); row.update(changed)
            self.backend.rows = [row]
            self.assertEqual(self.commands.details('rule-A').actions, ())

    def test_active_and_unknown_linked_jobs_block_all_updates(self):
        self.adopt()
        for job in (dict(ID='j', RuleID='rule-A', Time=NOW-1),
                    dict(ID='j', RuleID='rule-A', Time=NOW+1000, Recording=True),
                    dict(ID='j', Time=NOW+1000),
                    dict(ID='j', RuleID='rule-A', Time=NOW+1000, Active=None)):
            self.backend.internal = [dict(Duration=900, **job)]
            self.backend.public = [visible(j) for j in self.backend.internal]
            view = self.commands.details('rule-A')
            self.assertEqual(view.actions, ())
            self.assertTrue(view.activity_blocked)
            self.assertIsNone(view.token)
        self.assertEqual(self.backend.writes, [])

    def test_new_activity_after_review_still_blocks_dispatch(self):
        self.adopt()
        view = self.commands.details('rule-A')
        self.assertIn('remove', view.actions)
        job = dict(ID='j', RuleID='rule-A', Time=NOW+1000, Duration=900, Recording=True)
        self.backend.internal, self.backend.public = [job], [visible(job)]
        with self.assertRaises(ManagerError) as caught:
            self.commands.execute('remove', token=view.token, confirmed=True)
        self.assertEqual(caught.exception.code, 'activity')
        self.assertEqual(len(self.store.root['history']), 1)
        self.assertEqual(self.backend.writes, [])

    def test_same_name_refused_before_intent_and_by_payload_contract(self):
        self.adopt()
        view = self.commands.details('rule-A')
        before = RuleSnapshot.parse(self.backend.rows[0])
        name = before.payload()['Name']
        with self.assertRaises(ManagerError) as caught:
            self.commands.execute('rename', token=view.token, confirmed=True, name=name)
        self.assertEqual(caught.exception.code, 'unchanged')
        self.assertEqual(len(self.store.root['history']), 1)
        self.assertIsNone(self.store.root['pending'])
        self.assertEqual(self.backend.writes, [])
        with self.assertRaises(SeriesContractError):
            rename_payload(RuleRef.from_snapshot(before, BINDING), before, BINDING, name)

    def test_legacy_same_name_burn_without_receipt_cannot_reconcile_as_complete(self):
        self.adopt()
        row = self.backend.rows[0]
        self.store.intent('rename', 'a'*64, RuleSnapshot.parse(row), row, self.backend.actual)
        self.store.dispatch()  # Simulate the old durable burn followed by no PUT.
        prior = deepcopy(self.store.root)
        self.assertIsNone(prior['history'][-1]['wire'])
        raw, outcome = successor(encode(prior), BINDING, self.backend.actual,
                                 dict(rules=[row], jobs=[], public=[], details={'rule-A': row}))
        self.assertEqual(outcome, 'blocked')
        after = decode(raw)
        self.assertEqual((after['pending'], after['history']), (prior['pending'], prior['history']))
        self.assertEqual(self.backend.writes, [])

        # Control: a genuinely changed, independently observed Name can still
        # satisfy the existing verifier even without a complete response receipt.
        renamed = dict(row, Name='Changed provider name')
        prior['history'][-1]['body'] = renamed
        raw, outcome = successor(encode(prior), BINDING, self.backend.actual,
                                 dict(rules=[renamed], jobs=[], public=[], details={'rule-A': renamed}))
        self.assertEqual(outcome, 'clear')
        self.assertIsNone(decode(raw)['pending'])

    def test_fanout_future_jobs_can_change_without_frozen_baseline(self):
        self.adopt()
        for count, operation in ((2, 'pause'), (50, 'resume')):
            self.backend.internal = [dict(ID='j'+str(i), RuleID='rule-A', Time=NOW+1000+i, Duration=900,
                                          Recording=False) for i in range(count)]
            self.backend.public = [visible(j) for j in self.backend.internal]
            view = self.commands.details('rule-A')
            self.commands.execute(operation, token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, ['pause', 'resume'])
        self.assertEqual(len(self.backend.internal), 50)

    def test_public_pair_conflict_or_missing_job_blocks(self):
        for public in ([], [dict(ID='j', rule_id='foreign', Time=NOW+1000)]):
            with self.assertRaises(Exception):
                associated_inactive([dict(ID='j', RuleID='rule-A', Time=NOW+1000)], public, 'rule-A', NOW)

    def test_actual_public_lowercase_pair_qualifies_future_inactivity(self):
        internal = dict(ID='j', RuleID='rule-A', Time=NOW+1000, Duration=900)
        self.assertEqual(associated_inactive([internal], [visible(internal)], 'rule-A', NOW), ('j',))

    def test_ended_failed_unowned_job_excluded_only_with_exact_terminal_proof(self):
        job = dict(ID='failed', RuleID='', Time=NOW-1000, Duration=900,
                   Failed=True, Dead=True, FileID='')
        public = dict(id='failed', start_time=NOW-1000, end_time=NOW-100)
        self.assertEqual(associated_inactive([job], [public], 'rule-A', NOW), ())
        for left, right, at in (
            (dict(job, Failed=False), [public], NOW),
            (dict(job, Dead=False), [public], NOW),
            (dict(job, Recording=True), [public], NOW),
            (dict(job, FileID='file'), [public], NOW),
            ({k:v for k,v in job.items() if k!='RuleID'}, [public], NOW),
            (dict(job, RuleID='rule-A'), [public], NOW),
            (job, [dict(public, rule_id='rule-A')], NOW),
            (job, [dict(public, item={'file_id':'file'})], NOW),
            (job, [dict(public, end_time=NOW-99)], NOW),
            (job, [], NOW), (job, [public], NOW-95),
        ):
            with self.assertRaises(ManagerError):
                associated_inactive([left], right, 'rule-A', at)

    def test_response_preserved_and_pending_survives_transport_uncertainty(self):
        self.adopt()
        self.backend.fail_reply = True
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('pause', token=view.token, confirmed=True)
        root = decode(OperationStore.inspect(self.temp.name, Scope.SERIES).payload)
        entry = root['history'][root['pending']]
        self.assertEqual(entry['returned_id'], 'rule-A')
        self.assertTrue(json.loads(base64.b64decode(entry['wire']['raw_base64']))['Paused'])
        blocked = self.commands.details('rule-A')
        self.assertEqual(blocked.actions, ())
        self.assertTrue(blocked.control_blocked)
        self.assertIsNone(blocked.token)

    def test_incomplete_wrong_id_cannot_reconcile_with_positive_target_readback(self):
        self.adopt()
        approval = self.commands.details('rule-A')
        self.assertIn('pause', approval.actions)
        prior = self.backend.rows[0]
        afterward = dict(prior, Paused=True, UpdatedAt=2)
        self.store.intent('pause', 'a'*64, RuleSnapshot.parse(prior), None, self.backend.actual)
        response = Response(dict(sparse(afterward), ID='rule-B'))
        read = response.read1

        def interrupted(amount):
            if not response.raw:
                raise OSError('interrupted fake stream')
            return read(amount)

        response.read1 = interrupted
        status = dict(version=self.backend.actual)
        opener = Opener([Response(status), response])
        client = SeriesHTTP(CONFIG, opener=opener)
        client.verify_status()
        with self.assertRaises(ManagerError):
            client.mutate(self.store.dispatch(), capture=self.store.capture)
        burned = deepcopy(self.store.root)
        entry = burned['history'][burned['pending']]
        self.assertEqual(entry['returned_id'], 'rule-B')
        self.assertFalse(entry['wire']['complete'])

        # Fully qualified, independent GETs prove A's expected state, not the
        # identity of the incomplete mutation receipt.
        status_opener = Opener([Response(status), Response(status), Response([afterward]),
                                Response([]), Response([]), Response(afterward), Response(status)])
        commands = SeriesManagerCommands(CONFIG, self.store, lambda config: SeriesHTTP(config, opener=status_opener))
        self.assertEqual(commands.status().error, 'pending')
        durable = decode(OperationStore.inspect(self.temp.name, Scope.SERIES).payload)
        self.assertTrue(durable['blocked'])
        self.assertEqual((durable['pending'], durable['history']), (burned['pending'], burned['history']))
        self.assertEqual(durable['records'][0]['last'], prior)
        self.assertEqual(len(status_opener.requests), 7)
        self.assertTrue(all(request.method == 'GET' for request in status_opener.requests))
        self.backend.rows = [afterward]
        with self.assertRaises(ManagerError) as caught:
            self.commands.execute('pause', token=approval.token, confirmed=True)
        self.assertEqual(caught.exception.code, 'pending')
        view = self.commands.details('rule-A')
        self.assertTrue(view.control_blocked)
        self.assertEqual(view.actions, ())
        self.assertIsNone(view.token)
        self.assertEqual(self.backend.writes, [])

        # Compatibility controls: no identity annotation in older entries, or
        # an incomplete receipt naming the exact intended rule, do not conflict.
        for returned in (None, 'rule-A'):
            with self.subTest(returned=returned):
                root = deepcopy(burned)
                test_entry = root['history'][root['pending']]
                test_entry['returned_id'] = returned
                test_entry['wire'] = (None if returned is None else dict(test_entry['wire'],
                    raw_base64=base64.b64encode(json.dumps(sparse(afterward)).encode()).decode()))
                raw, outcome = successor(encode(root), BINDING, self.backend.actual,
                    dict(rules=[afterward], jobs=[], public=[], details={'rule-A': afterward}))
                self.assertEqual(outcome, 'clear')
                self.assertIsNone(decode(raw)['pending'])

    def test_incomplete_wire_only_checkpoint_checks_id_against_exact_readback(self):
        self.adopt()
        before = self.backend.rows[0]
        after = dict(before, Paused=True, UpdatedAt=2)
        status = dict(version=self.backend.actual)
        self.store.intent('pause', 'a'*64, RuleSnapshot.parse(before), None, self.backend.actual)
        response = Response(dict(sparse(after), ID='rule-B'))
        read = response.read1

        def interrupted(amount):
            if not response.raw:
                raise OSError('interrupted fake stream')
            return read(amount)

        def raw_checkpoint_only(wire, returned_id=None):
            if returned_id is not None:
                self.assertEqual(returned_id, 'rule-B')
                raise ManagerError('storage')  # Stop between raw and decoded-ID checkpoints.
            self.store.capture(wire)

        response.read1 = interrupted
        client = SeriesHTTP(CONFIG, opener=Opener([Response(status), response]))
        client.verify_status()
        with self.assertRaises(ManagerError) as stopped:
            client.mutate(self.store.dispatch(), capture=raw_checkpoint_only)
        self.assertEqual(stopped.exception.code, 'storage')
        payload = OperationStore.inspect(self.temp.name, Scope.SERIES).payload
        burned = decode(payload)
        index = burned['pending']
        entry = burned['history'][index]
        self.assertIsNone(entry['returned_id'])
        self.assertFalse(entry['wire']['complete'])
        self.assertEqual(json.loads(base64.b64decode(entry['wire']['raw_base64']))['ID'], 'rule-B')

        reads = dict(rules=[after], jobs=[], public=[], details={'rule-A': after})
        raw, outcome = successor(payload, BINDING, self.backend.actual, reads)
        blocked = decode(raw)
        self.assertEqual(outcome, 'blocked')
        self.assertEqual((blocked['pending'], blocked['history']), (index, burned['history']))
        self.assertEqual(blocked['records'][0]['last'], before)

        # Same interruption, same intended reply ID, and the same qualified readback.
        entry['wire']['raw_base64'] = base64.b64encode(json.dumps(sparse(after)).encode()).decode()
        raw, outcome = successor(encode(burned), BINDING, self.backend.actual, reads)
        cleared = decode(raw)
        self.assertEqual(outcome, 'clear')
        self.assertIsNone(cleared['pending'])
        self.assertEqual(cleared['records'][0]['last'], after)
        self.assertIsNone(cleared['history'][index]['returned_id'])
        self.assertFalse(cleared['history'][index]['wire']['complete'])

    def test_status_distinguishes_cleared_unsent_intent_from_verified_write(self):
        self.adopt()
        before = self.backend.rows[0]
        status = dict(version=self.backend.actual)

        def status_for(row):
            opener = Opener([Response(status), Response(status), Response([row]), Response([]), Response([]),
                             Response(row), Response(status)])
            commands = SeriesManagerCommands(CONFIG, self.store, lambda config: SeriesHTTP(config, opener=opener))
            result = commands.status()
            self.assertIsNone(result.error)
            self.assertIsNone(decode(OperationStore.inspect(self.temp.name, Scope.SERIES).payload)['pending'])
            self.assertTrue(all(request.method == 'GET' for request in opener.requests))
            return result

        self.store.intent('pause', 'a'*64, RuleSnapshot.parse(before), None, self.backend.actual)
        self.assertEqual(status_for(before).status_outcome, 'unsent')
        self.assertEqual(self.store.record('rule-A')['last'], before)
        self.assertFalse(self.store.root['history'][-1]['dispatched'])

        self.store.intent('pause', 'b'*64, RuleSnapshot.parse(before), None, self.backend.actual)
        consume_dispatch(self.store.dispatch(), BINDING)  # Simulate initiated write with missing reply.
        after = dict(before, Paused=True, UpdatedAt=2)
        self.assertEqual(status_for(after).status_outcome, 'verified')
        self.assertEqual(self.store.record('rule-A')['last'], after)

    def test_capacity_failure_before_http_and_no_eviction(self):
        self.adopt()
        record = self.store.record('rule-A')
        # More than the pre-dispatch reserve can safely retain, still below 8MiB.
        for i in range(45):
            entry = deepcopy(self.store.root['history'][0])
            entry['token'] = format(i+1, '064x')
            entry['before']['ProviderMetadata'] = 'x'*60000
            self.store.root['history'].append(entry)
        self.store.save()
        before = deepcopy(self.store.root)
        view = self.commands.details('rule-A')
        with self.assertRaises(ManagerError):
            self.commands.execute('pause', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(self.store.root, before)
        self.assertEqual(record['id'], 'rule-A')

    def test_record_capacity_64_and_history_limit(self):
        self.adopt()
        original = deepcopy(self.store.root['records'][0])
        for i in range(1, 64):
            record = deepcopy(original)
            record['id'] = 'copy-'+str(i)
            for key in ('initial', 'last'): record[key]['ID'] = record['id']
            record['scope_token'] = format(i, '064x')
            entry = deepcopy(self.store.root['history'][0])
            entry['token'] = record['scope_token']
            entry['id'] = record['id']
            entry['before'] = deepcopy(record['initial'])
            self.store.root['history'].append(entry)
            self.store.root['records'].append(record)
        self.store.save()
        with self.assertRaises(ManagerError): self.store.reserve('adopt')
        original_history = deepcopy(self.store.root['history'][0])
        for i in range(len(self.store.root['history']), 256):
            entry = deepcopy(original_history)
            entry['token'] = format(i, '064x')
            self.store.root['history'].append(entry)
        self.store.save()
        with self.assertRaises(ManagerError): self.store.reserve('pause')
        self.assertEqual(len(self.store.root['records']), 64)

    def test_intent_save_failure_prevents_http_and_poison_claim(self):
        self.adopt()
        view = self.commands.details('rule-A')
        with patch.object(self.store.store, 'save', side_effect=StorageError('checkpoint_failed')):
            with self.assertRaises(ManagerError):
                self.commands.execute('pause', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])
        self.assertTrue(self.store.failed)

    def test_other_claim_cannot_execute(self):
        other = SeriesManagerStore(self.temp.name, BINDING)
        with self.assertRaises(ManagerError): other.open()
        other.close()

    def test_unrecognized_root_no_reinterpretation(self):
        with self.assertRaises(Exception): decode(encode({'protocol': 'old-manager'}))

    def test_create_zero_multi_long_future_and_multichannel_preview(self):
        event = SimpleNamespace(start=NOW-3600, title='Same title')
        for count in (0, 2, 50):
            self.backend.preview = [dict(ProgramID='EP'+str(i), Time=NOW+2000000+i,
                SeriesID='SH-source-2', Channels=['station-A', 'station-B']) for i in range(count)]
            self.backend.rows = []
            with patch('channels_dvr.series_manager_commands.selected_series', return_value='SH-source-2') as join:
                prepared = self.commands.prepare(event)
                self.assertEqual(len(json.loads(prepared.preview)), count)
                self.assertEqual(prepared.plan.body()['EQ'], {'SeriesID': 'SH-source-2'})
                self.commands.execute('create', token=prepared.token, confirmed=True)
                self.assertEqual(join.call_count, 3)  # Prepare, confirmed create and post-storage dispatch gate.
            self.assertEqual(self.store.record('created-ID')['provenance'], 'created')
            # New TEMP store for independent cases; no history reset in runtime.
            if count != 50:
                self.store.close()
                self.temp.cleanup()
                self.setUp()

    def test_source_rejoin_changes_id_despite_same_title_blocks_create(self):
        event = SimpleNamespace(start=NOW, title='Same title')
        with patch('channels_dvr.series_manager_commands.selected_series', side_effect=['source-1', 'source-2']):
            view = self.commands.prepare(event)
            with self.assertRaises(ManagerError):
                self.commands.execute('create', token=view.token, confirmed=True)
        self.assertEqual(self.backend.writes, [])

    def test_current_event_creation_uses_real_source_qualified_join_despite_title_collision(self):
        from test_metadata_models import channel, airing, guide_row, NOW as GUIDE_NOW
        from channels_dvr.models import ChannelKey, Event
        selected = Event('program', ChannelKey(CONFIG.namespace, 'source-b', '001'),
                         GUIDE_NOW, GUIDE_NOW+900, 'Synthetic show', 'Long')
        channels = [channel(), channel(source_id='source-b')]
        guide = [guide_row([airing(SeriesID='SH-source-a')]),
                 guide_row([airing(SeriesID='SH-source-b')], DeviceID='source-b')]
        def factory(config):
            client = self.backend.client(config)
            client.public_channels = lambda: deepcopy(channels)
            client.guide_window = lambda start: deepcopy(guide)
            return client
        self.commands._factory = factory
        self.now = GUIDE_NOW + 1
        view = self.commands.prepare(selected)
        self.assertEqual(view.plan.conditions()['EQ'], {'SeriesID': 'SH-source-b'})
        self.commands.execute('create', token=view.token, confirmed=True)
        self.assertEqual(self.store.record('created-ID')['initial']['EQ'], {'SeriesID': 'SH-source-b'})


class Response:
    def __init__(self, value, status=200, media='application/json', raw=None, encoding=None):
        self.raw = json.dumps(value).encode() if raw is None else raw
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = media
        if encoding: self.headers['Content-Encoding'] = encoding
    def read1(self, amount):
        chunk, self.raw = self.raw[:amount], self.raw[amount:]
        return chunk
    def close(self): pass


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
    def open(self, request, timeout):
        self.requests.append(request)
        return self.responses.pop(0)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='series-manager-test-')
        self.store = SeriesManagerStore(self.temp.name, BINDING)
        self.store.open()
    def tearDown(self):
        self.store.close(); self.temp.cleanup()
    def proof(self, operation='create', *, admit=None):
        self.store.intent(operation, 'a'*64, None if operation == 'create' else RuleSnapshot.parse(full()),
                          GeneralSeriesPlan('SH', 'Name').body() if operation == 'create' else None,
                          '2026.10.24.0621')
        return self.store.dispatch(admit=admit)
    def client(self, response):
        opener = Opener([Response({'version': '2026.10.24.0621'}), response])
        client = SeriesHTTP(CONFIG, opener=opener)
        client.verify_status()
        return client, opener
    def test_exact_routes_and_empty_pause_body(self):
        client, opener = self.client(Response(sparse(full())))
        client.mutate(self.proof('pause'), capture=self.store.capture)
        request = opener.requests[-1]
        self.assertTrue(request.full_url.endswith('/dvr/rules/rule-A/pause'))
        self.assertEqual(request.method, 'PUT')
        self.assertEqual(request.data, b'')
    def test_raw_and_id_before_bad_media_refusal(self):
        client, opener = self.client(Response(full(), media='text/plain'))
        with self.assertRaises(ManagerError): client.mutate(self.proof(), capture=self.store.capture)
        entry = self.store.root['history'][self.store.root['pending']]
        self.assertEqual(entry['returned_id'], 'rule-A')
        self.assertEqual(json.loads(base64.b64decode(entry['wire']['raw_base64']))['ID'], 'rule-A')

    def test_raw_and_id_before_bad_http_status_refusal(self):
        client, opener = self.client(Response(full(), status=500))
        with self.assertRaises(ManagerError): client.mutate(self.proof(), capture=self.store.capture)
        entry = self.store.root['history'][self.store.root['pending']]
        self.assertEqual(entry['returned_id'], 'rule-A')
        self.assertEqual(entry['wire']['status'], 500)
    def test_oversize_keeps_full_bounded_prefix_in_pending(self):
        client, opener = self.client(Response(None, raw=b'x'*4194305))
        with self.assertRaises(ManagerError): client.mutate(self.proof(), capture=self.store.capture)
        entry = self.store.root['history'][self.store.root['pending']]
        self.assertEqual(len(base64.b64decode(entry['wire']['raw_base64'])), 4194304)
        self.assertFalse(entry['wire']['complete'])
    def test_named404_only_literal_null_not_missing_shape(self):
        client, _ = self.client(Response(None, status=404, raw=b'null'))
        self.assertIsNone(client.rule_detail('rule-A'))
        client, _ = self.client(Response({}, status=404))
        with self.assertRaises(ManagerError): client.rule_detail('rule-A')
    def test_bare_id_cannot_write_and_endpoint_alias_rejected(self):
        client, opener = self.client(Response(full()))
        with self.assertRaises(ManagerError): client.mutate('rule-A', capture=self.store.capture)
        with self.assertRaises(Exception): client.rule_detail('new')
        self.assertEqual(len(opener.requests), 1)
    def test_no_retry_on_same_transport(self):
        client, opener = self.client(Response(full()))
        proof = self.proof()
        client.mutate(proof, capture=self.store.capture)
        with self.assertRaises(ManagerError): client.mutate(proof, capture=self.store.capture)
        self.assertEqual(len(opener.requests), 2)

    def test_internal_dispatch_cannot_bypass_durable_proof_or_change_target(self):
        client, opener = self.client(Response(full()))
        for operation in ('create', 'rename', 'pause', 'resume', 'remove'):
            with self.assertRaises(ManagerError):
                client._request(operation, suffix='rule-A')
        proof = self.proof('pause')
        with self.assertRaises(ManagerError):
            client._request('pause', suffix='foreign/pause', proof=proof, capture=self.store.capture)
        self.assertEqual(len(opener.requests), 1)

    def test_proof_cannot_be_replayed_through_another_client(self):
        client, opener = self.client(Response(full()))
        proof = self.proof()
        client.mutate(proof, capture=self.store.capture)
        second, second_opener = self.client(Response(full()))
        with self.assertRaises(ManagerError): second.mutate(proof, capture=self.store.capture)
        self.assertEqual(len(second_opener.requests), 1)

    def test_revoked_burn_never_opens_or_captures_and_cannot_be_replayed(self):
        client, opener = self.client(Response(full()))
        proof = self.proof('pause', admit=lambda: False)
        with self.assertRaises(ManagerError) as caught:
            client.mutate(proof, capture=self.store.capture)
        self.assertEqual(caught.exception.code, 'closed')
        self.assertTrue(self.store.mark_undispatched(proof))
        root = decode(OperationStore.inspect(self.temp.name, Scope.SERIES).payload)
        entry = root['history'][root['pending']]
        self.assertEqual((entry['state'], entry['dispatched'], entry['wire']), ('intent', False, None))
        self.assertEqual(len(opener.requests), 1)
        second, second_opener = self.client(Response(full()))
        with self.assertRaises(ManagerError):
            second.mutate(proof, capture=self.store.capture)
        self.assertEqual(len(second_opener.requests), 1)

    def test_late_reply_id_checkpoint_precedes_deadline_refusal(self):
        now = [0.0]
        response = Response(full())
        original_read = response.read1
        def read(amount):
            chunk = original_read(amount)
            if not chunk: now[0] = 10.0
            return chunk
        response.read1 = read
        opener = Opener([Response({'version': '2026.10.24.0621'}), response])
        client = SeriesHTTP(CONFIG, opener=opener, clock=lambda: now[0])
        client.verify_status()
        with self.assertRaises(ManagerError): client.mutate(self.proof(), capture=self.store.capture)
        entry = self.store.root['history'][-1]
        self.assertEqual(entry['returned_id'], 'rule-A')
        self.assertTrue(entry['wire']['complete'])

    def test_decodable_prefix_identity_survives_read_exception_unqualified(self):
        response = Response(full())
        original_read = response.read1
        def read(amount):
            if not response.raw: raise OSError('private endpoint must not escape')
            return original_read(amount)
        response.read1 = read
        client, _ = self.client(response)
        with self.assertRaises(ManagerError) as error: client.mutate(self.proof(), capture=self.store.capture)
        self.assertNotIn('private', str(error.exception))
        entry = self.store.root['history'][-1]
        self.assertEqual(entry['returned_id'], 'rule-A')
        self.assertFalse(entry['wire']['complete'])


class UITests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.results = []
        self.answers = []
        self.shown = []
        self.owner = threading.get_ident()
        self.config = CONFIG
        self.scope = object()
        self.presentation = object()
        self.event = SimpleNamespace(start=NOW, title='Title')
        parent = self
        class Dialog:
            def select(self, *args, **kwargs): return parent.answers.pop(0) if parent.answers else -1
            def yesno(self, *args, **kwargs):
                parent.assertEqual(kwargs.get('defaultbutton'), 10)
                return False
            def ok(self, *args, **kwargs): pass
            def input(self, *args, **kwargs): return 'Edited Name'
        class Worker:
            config = CONFIG
            def submit(self, operation, **values): parent.calls.append((operation, values)); return True
            def poll(self): return parent.results.pop(0) if parent.results else None
            def close(self): parent.calls.append(('close', {}))
        def owner(): parent.assertEqual(threading.get_ident(), parent.owner)
        self.ui = SeriesManagerUI(assert_owner=owner, dialog=Dialog, profile=lambda: '/unit-own-profile',
            config=lambda: self.config, selection=lambda: self.event,
            viewer=lambda heading, body: self.shown.append(body) or True, strings=capture(), default_no=10,
            source_scope=lambda: self.scope, presentation_scope=lambda: self.presentation,
            worker_factory=lambda *a: Worker())
    def test_global_list_independent_of_guide(self):
        self.event = None
        self.answers = [0]
        self.ui.request()
        self.assertEqual(self.calls, [('list', {})])

    def test_dvr_status_does_not_show_verified_for_undispatched_intent(self):
        dvr = DvrUI(SimpleNamespace(_paint_pending=False))
        dvr.notice = 'dvr_series_pending'
        self.ui.request_dvr(None, lambda: True, dvr.status_finished, source_current=lambda: True)
        self.results = [ManagerView('status', status_outcome='unsent')]
        self.ui.poll()
        self.assertEqual(self.shown, [FALLBACK['dvr_series_unsent']])
        self.assertEqual(dvr.notice, 'dvr_series_unsent')
        self.assertTrue(dvr.w._paint_pending)

    def test_guide_status_releases_only_the_exact_source_notice(self):
        dvr = DvrUI(SimpleNamespace(_paint_pending=False))
        self.ui._status_finished = dvr.status_finished
        for same_source in (False, True):
            with self.subTest(same_source=same_source):
                dvr.notice = 'dvr_series_pending'
                self.answers = [2]  # Guide's explicit read-only status.
                self.ui.request()
                self.assertEqual(self.calls[-1], ('status', {}))
                self.presentation = object()  # Route changed; no stale modal or follow-up list.
                if not same_source:
                    self.scope = object()
                self.results = [ManagerView('status', status_outcome='unsent')]
                self.ui.poll()
                self.assertEqual(dvr.notice, 'dvr_series_unsent' if same_source else 'dvr_series_pending')
                self.assertFalse(self.shown)
                self.assertNotIn(('list', {}), self.calls)
                self.results.clear()

    def test_late_pass_list_does_not_open_over_another_route(self):
        self.answers = [0]
        self.ui.request()
        self.presentation = object()
        self.results = [ManagerView('list', rows=rule_rows([full()])[0:1])]
        self.answers = [0]  # would request row details if the stale chooser opened
        self.ui.poll()
        self.assertEqual(self.answers, [0])
        self.assertEqual(self.calls, [('list', {})])
    def test_preview_dismiss_and_no_confirmation_never_mutates(self):
        self.answers = [1]
        self.ui.request()
        self.results = [ManagerView('prepare', token='a'*64, plan=GeneralSeriesPlan('SH', 'Title'), preview='[]')]
        self.ui.poll()
        self.assertEqual([c[0] for c in self.calls], ['prepare', 'abort'])
        self.assertIn('no end date', self.shown[0])
    def test_adoption_no_never_mutates(self):
        self.answers = [0]
        self.ui.request()
        row = rule_rows([full()])[0]
        self.results = [ManagerView('details', row=row, token='a'*64, actions=('adopt',))]
        self.answers = [0]
        self.ui.poll()
        self.assertEqual([c[0] for c in self.calls], ['list', 'abort'])
    def test_reordered_localized_action_dispatch_uses_stable_ids(self):
        self.answers = [0]
        self.ui.request()
        self.ui.strings = dict(FALLBACK, series_remove='renamed-display', series_pause='other-display')
        self.results = [ManagerView('details', row=rule_rows([full()])[0], token='a'*64, actions=('remove', 'pause'))]
        self.answers = [1]
        self.ui.poll()
        self.assertEqual(self.calls[-1][0], 'abort')
    def test_padding_review_only_queues_the_exact_field_after_explicit_yes(self):
        self.answers = [0]
        self.ui.request()
        row = rule_rows([full()])[0]
        for confirmed in (False, True):
            self.answers = [0, 1]
            self.results = [ManagerView('details', row=row, token='a'*64, actions=('padding',))]
            original = self.ui._modal
            def modal(generation, method, *args, **kwargs):
                if method == 'input':
                    self.assertEqual(kwargs['defaultt'], '0')
                    return '-90'
                if method == 'yesno':
                    self.assertEqual(kwargs['defaultbutton'], 10)
                    self.assertIn('0 → -90 seconds', args[1])
                    self.assertIn('earlier than the listed end', args[1])
                    return confirmed
                return original(generation, method, *args, **kwargs)
            self.ui._modal = modal
            self.ui.poll()
            self.ui._modal = original
            self.assertEqual(self.calls[-1], ('padding', {'token':'a'*64, 'confirmed':True,
                'padding':{'PaddingEnd': -90}}) if confirmed else ('abort', {}))

    def test_team_lookup_form_keeps_exact_team_selection_and_review_seal(self):
        self.answers = [0, 0]
        self.assertTrue(self.ui.new_scoped())
        self.assertEqual(self.calls, [('team_search', {'query': 'Edited Name'})])
        self.answers = [0]

        def edit(form):
            self.assertTrue(form.team_locked)
            self.assertEqual((form.match, form.name), ('fixture-team', 'Fixture Team'))
            return form.change('episodes', False).change('channel', '28.1')

        self.ui._editor = edit
        self.results = [ManagerView('team_search', teams=(('fixture-team', 'Fixture Team'),), token='team-seal')]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('prepare_scoped', dict(family='team', name='Fixture Team',
            match='fixture-team', new_only=False, channel='28.1', team_token='team-seal')))
        plan = ScopedCreatePlan('team', 'Fixture Team', 'fixture-team', False, '28.1')
        self.results = [ManagerView('prepare_scoped', token='create-seal', plan=plan, preview='0')]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('abort', {}))
        self.assertNotIn('create', [operation for operation, _ in self.calls])

    def test_advanced_edit_submits_only_new_title_then_exact_confirmed_scope(self):
        row = rule_rows([dict(full(), EQ={'Title': 'Old exact title', 'Tags': 'New', 'Channel': '28.1'})])[0]
        self.ui._write_allowed = lambda key: key == CHANGE
        self.assertTrue(self.ui.request_dvr(row, lambda: True, lambda _: None, source_current=lambda: True, edit=True))
        self.ui._editor = lambda form: form.change('match', 'New exact title')
        self.results = [ManagerView('details', row=row, token='before', actions=('scope',))]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('scope_preview', dict(token='before', title='New exact title')))
        modal = self.ui._modal

        def confirm(generation, method, *args, **kwargs):
            if method == 'yesno':
                self.assertEqual(kwargs['defaultbutton'], 10)
                self.assertIn('Old exact title → New exact title', args[1])
                return True
            return modal(generation, method, *args, **kwargs)

        self.ui._modal = confirm
        self.results = [ManagerView('scope_preview', row=row, token='after', scope=('New exact title', 0))]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('scope', dict(token='after', confirmed=True)))

    def test_form_cannot_promote_stale_scope_changed_permission_or_failed_adapter(self):
        row = rule_rows([full()])[0]
        for outcome in ('cancelled', 'permission', 'stale', 'injected', 'adapter'):
            with self.subTest(outcome=outcome):
                allowed = {CHANGE}
                self.ui.close()
                self.calls.clear()
                self.ui._write_allowed = lambda key: key in allowed
                self.assertTrue(self.ui.request_dvr(row, lambda: True, lambda _: None, source_current=lambda: True, edit=True))
                self.results = [ManagerView('details', row=row, token='before', actions=('scope',))]

                def editor(form):
                    if outcome == 'cancelled':
                        return None
                    if outcome == 'permission':
                        allowed.clear()
                    if outcome == 'stale':
                        self.scope = object()
                    if outcome == 'adapter':
                        raise RuntimeError('failed adapter')
                    changed = form.change('episodes', True)
                    return replace(changed, match='different-id') if outcome == 'injected' else changed

                self.ui._editor = editor
                self.ui.poll()
                expected = 'close' if outcome == 'stale' else 'abort'
                self.assertEqual(self.calls, [('details', {'key': row.key}), (expected, {})])

    def test_disabled_create_and_unresponsive_review_do_not_confirm_or_mutate(self):
        self.ui._write_allowed = lambda key: False
        self.ui._editor = lambda form: self.fail('disabled editor opened')
        self.assertFalse(self.ui.new_scoped())
        self.assertEqual(self.calls, [])
        self.ui._write_allowed = lambda key: key == CREATE
        self.ui._editor = lambda form: form.change('match', 'Fixture')
        self.answers = [1]
        self.assertTrue(self.ui.new_scoped())
        self.results = [ManagerView('prepare_scoped', error='network')]
        self.ui.poll()
        self.assertEqual([operation for operation, _ in self.calls], ['prepare_scoped'])
        self.assertEqual(self.shown, [FALLBACK['dvr_pass_review_refresh']])

    def test_disconnect_before_result_revokes_ui(self):
        self.answers = [0]
        self.ui.request()
        self.config = None
        self.ui.poll()
        self.assertIsNone(self.ui.worker)

    def test_source_generation_revokes_even_with_equal_event_and_config(self):
        self.answers = [1]
        self.ui.request()
        self.scope = object()
        self.results = [ManagerView('prepare', token='a'*64, plan=GeneralSeriesPlan('SH', 'Title'), preview='[]')]
        self.ui.poll()
        self.assertIsNone(self.ui.worker)
        self.assertNotIn('create', [c[0] for c in self.calls])

    def test_pending_request_does_not_replace_selected_review(self):
        self.answers = [1]
        self.ui.request()
        selected = self.ui._event
        self.ui.request()
        self.assertIs(self.ui._event, selected)
        self.assertEqual(len(self.calls), 1)

    def test_all_supported_action_no_confirmations_send_only_abort(self):
        self.answers = [0]
        self.ui.request()
        for action in ('rename', 'pause', 'resume', 'remove', 'refresh_consent'):
            self.results = [ManagerView('details', row=rule_rows([full()])[0], token='a'*64, actions=(action,))]
            self.answers = [0]
            self.ui.poll()
            self.assertEqual(self.calls[-1][0], 'abort')
        self.assertFalse(any(k in {'rename', 'pause', 'resume', 'remove', 'refresh_consent'} for k, _ in self.calls))

    def test_dvr_details_and_confirmation_are_bound_to_the_originating_selection(self):
        row = rule_rows([full()])[0]
        origin = self.presentation
        self.ui.request_dvr(row, lambda: self.presentation is origin, lambda result: self.fail('late result'),
                            source_current=lambda: True)
        self.assertEqual(self.calls, [('details', {'key': row.key})])
        self.presentation = object()
        self.results = [ManagerView('details', row=row, token='a'*64, actions=('adopt',))]
        self.answers = [0]
        self.ui.poll()
        self.assertFalse(self.shown)
        self.assertEqual(self.answers, [0])
        self.assertEqual([operation for operation, _ in self.calls], ['details', 'close'])

    def test_dvr_adoption_routes_only_after_confirmation_and_never_queues_legacy_list(self):
        row = rule_rows([full()])[0]
        completed = []
        dialog = self.ui._dialog()
        original = dialog.yesno
        self.ui._dialog = lambda: dialog
        self.ui.request_dvr(row, lambda: True, completed.append, source_current=lambda: True)
        self.answers = [0]
        self.results = [ManagerView('details', row=row, token='a'*64, actions=('adopt',))]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('abort', {}))
        self.results = [ManagerView('abort')]
        self.ui.poll()
        self.assertEqual(completed, [])

        def confirm(*args, **kwargs):
            original(*args, **kwargs)  # asserts the named default No affordance
            return True

        dialog.yesno = confirm
        self.ui.request_dvr(row, lambda: True, completed.append, source_current=lambda: True)
        self.answers = [0]
        self.results = [ManagerView('details', row=row, token='b'*64, actions=('adopt',))]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('adopt', {'token': 'b'*64, 'confirmed': True}))
        result = ManagerView('adopt')
        self.results = [result]
        self.ui.poll()
        self.assertEqual(completed, [result])
        self.assertNotIn('list', [operation for operation, _ in self.calls])

    def test_dvr_yes_from_retired_selection_never_dispatches(self):
        row = rule_rows([full()])[0]
        origin = self.presentation
        dialog = self.ui._dialog()

        def late_yes(*args, **kwargs):
            self.assertEqual(kwargs.get('defaultbutton'), 10)
            self.presentation = object()
            return True

        dialog.yesno = late_yes
        self.ui._dialog = lambda: dialog
        self.ui.request_dvr(row, lambda: self.presentation is origin, lambda result: self.fail('late result'),
                            source_current=lambda: True)
        self.answers = [0]
        self.results = [ManagerView('details', row=row, token='a'*64, actions=('pause',))]
        self.ui.poll()
        self.assertEqual([operation for operation, _ in self.calls], ['details', 'close'])

    def test_dvr_does_not_retarget_a_changed_snapshot(self):
        row, other = rule_rows([full(), full('rule-B')])
        completed = []
        self.ui.request_dvr(row, lambda: True, completed.append, source_current=lambda: True)
        self.results = [ManagerView('details', row=other, token='a'*64, actions=('remove',))]
        self.answers = [0]
        self.ui.poll()
        self.assertEqual(self.answers, [0])
        self.assertEqual([result.error for result in completed], ['stale'])
        self.assertEqual([operation for operation, _ in self.calls], ['details', 'close'])

    def test_confirmed_outcome_is_source_wide_but_does_not_open_on_another_row(self):
        row = rule_rows([full()])[0]
        dialog = self.ui._dialog()
        dialog.yesno = lambda *args, **kwargs: True
        self.ui._dialog = lambda: dialog
        for error, same_source in ((None, True), ('pending', True), (None, False)):
            with self.subTest(error=error, same_source=same_source):
                completed, selection, source = [], [row.key], [True]
                self.ui.request_dvr(row, lambda: selection[0] == row.key, completed.append,
                                    source_current=lambda: source[0])
                self.answers = [0]
                self.results = [ManagerView('details', row=row, token='a'*64, actions=('pause',))]
                self.ui.poll()
                self.assertEqual(self.calls[-1][0], 'pause')
                selection[0] = 'rule-B'
                self.scope = object()  # A metadata refresh does not replace this DVR source.
                source[0] = same_source
                shown = len(self.shown)
                result = ManagerView('pause', error=error)
                self.results = [result]
                self.ui.poll()
                self.assertEqual(len(self.shown), shown)
                self.assertEqual(completed, [result] if same_source else [])

    def test_guide_and_dvr_unchanged_input_never_reach_confirmation(self):
        row = rule_rows([full()])[0]
        dialog = self.ui._dialog()
        dialog.input = lambda *args, **kwargs: kwargs['defaultt']
        dialog.yesno = lambda *args, **kwargs: self.fail('unchanged name prompted confirmation')
        self.ui._dialog = lambda: dialog
        for dvr in (False, True):
            if dvr:
                self.ui.request_dvr(row, lambda: True, lambda result: None, source_current=lambda: True)
            else:
                self.answers = [0]
                self.ui.request()
            self.answers = [0]
            self.results = [ManagerView('details', row=row, token='a'*64, actions=('rename',))]
            self.ui.poll()
            self.assertEqual(self.calls[-1], ('abort', {}))
            self.results = [ManagerView('abort')]
            self.ui.poll()
        self.assertNotIn('rename', [op for op, _ in self.calls])

    def test_guide_create_cannot_take_a_replacement_selection_from_the_menu(self):
        dialog = self.ui._dialog()

        def change_selection(*args, **kwargs):
            self.event = SimpleNamespace(start=NOW + 3600, title='Replacement')
            return 1  # Create from selected Guide programme.

        dialog.select = change_selection
        self.ui._dialog = lambda: dialog
        self.ui.request()
        self.assertNotIn('prepare', [op for op, _ in self.calls])

    def test_pagination_uses_captured_keys_and_preserves_all_rows(self):
        self.answers = [0]
        self.ui.request()
        rows = rule_rows([full('r-'+str(i)) for i in range(101)])
        self.results = [ManagerView('list', rows=rows)]
        self.answers = [50, 0]
        self.ui.poll()
        self.assertEqual(self.calls[-1], ('details', {'key': 'r-50'}))
    def test_hub_registry_keeps_explicit_localized_series_workflow(self):
        self.assertNotIn('series.manager', LABELS)
        self.assertEqual(LABELS['dvr.edit_pass'], 'pass_studio_edit')
        self.assertTrue(all(key in IDS for key in LABELS.values()))
        self.assertNotIn('series.create', LABELS)
        self.assertNotIn('series.remove', LABELS)
    def test_all_series_strings_present_in_real_po(self):
        from channels_dvr.series_manager_catalog import ROWS
        path = Path(__file__).absolute().parents[1]/'script.channelsdvr.hub/resources/language/resource.language.en_gb/strings.po'
        raw = path.read_bytes()
        for key, number, english in ROWS:
            self.assertIn(('msgctxt "#'+str(number)+'"').encode(), raw)
            self.assertIn(json.dumps(english, ensure_ascii=False).encode(), raw)


class WorkerTests(unittest.TestCase):
    def test_disconnect_while_dequeued_preflight_read_is_blocked_never_dispatches(self):
        with tempfile.TemporaryDirectory(prefix='series-manager-test-') as profile:
            backend = FakeBackend()
            blocked, release = threading.Event(), threading.Event()

            def factory(path, binding):
                backend.store = SeriesManagerStore(path, binding)
                return backend.store

            worker = SeriesManagerWorker(CONFIG, profile, client_factory=backend.client, store_factory=factory)

            def run(operation, **values):
                self.assertTrue(worker.submit(operation, **values))
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    result = worker.poll()
                    if result is not None:
                        return result
                    time.sleep(.002)
                self.fail('worker result timeout')

            def hold_preflight():
                blocked.set()
                if not release.wait(5):
                    raise AssertionError('test did not release preflight')

            try:
                review = run('details', key='rule-A')
                self.assertIsNone(run('adopt', token=review.token, confirmed=True).error)
                review = run('details', key='rule-A')
                backend.on_jobs = hold_preflight
                self.assertTrue(worker.submit('pause', token=review.token, confirmed=True))
                self.assertTrue(blocked.wait(5))
                worker.close()  # Owner-side disconnect: must return without joining this read.
                self.assertFalse(worker.finished)
            finally:
                worker.close()
                release.set()
                if worker._thread is not None:
                    worker._thread.join(5)
                    self.assertFalse(worker._thread.is_alive())
            self.assertEqual(backend.writes, [])
            self.assertFalse(backend.rows[0]['Paused'])
            self.assertIsNone(worker.poll())
            root = decode(OperationStore.inspect(profile, Scope.SERIES).payload)
            entry = root['history'][root['pending']]
            self.assertEqual((entry['operation'], entry['state'], entry['dispatched']), ('pause', 'intent', False))
            self.assertIsNone(entry['wire'])

    def test_post_dispatch_checkpoint_failures_remain_uncertain_and_block_retry(self):
        for checkpoint in ('capture', 'finish'):
            with self.subTest(checkpoint=checkpoint), tempfile.TemporaryDirectory(prefix='series-manager-test-') as profile:
                backend = FakeBackend()

                def factory(path, binding):
                    store = SeriesManagerStore(path, binding)
                    backend.store = store
                    save = store.store.save

                    def refuse(raw):
                        entry = decode(raw)['history'][-1]
                        if entry['operation'] == 'pause' and (
                                (checkpoint == 'capture' and entry['wire'] is not None)
                                or (checkpoint == 'finish' and entry['state'] == 'complete')):
                            raise StorageError('checkpoint_failed')
                        return save(raw)

                    store.store.save = refuse
                    return store

                worker = SeriesManagerWorker(CONFIG, profile, client_factory=backend.client, store_factory=factory)

                def run(operation, **values):
                    self.assertTrue(worker.submit(operation, **values))
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        result = worker.poll()
                        if result is not None:
                            return result
                        time.sleep(.002)
                    self.fail('worker result timeout')

                try:
                    view = run('details', key='rule-A')
                    self.assertIsNone(run('adopt', token=view.token, confirmed=True).error)
                    view = run('details', key='rule-A')
                    result = run('pause', token=view.token, confirmed=True)
                    self.assertEqual(result.error, 'pending')
                    self.assertTrue(backend.rows[0]['Paused'])
                    durable = decode(OperationStore.inspect(profile, Scope.SERIES).payload)
                    self.assertEqual(durable['history'][durable['pending']]['state'], 'unknown')
                    self.assertTrue(backend.store.failed)
                    self.assertEqual(run('details', key='rule-A').error, 'storage')
                    self.assertIsNotNone(run('pause', token=view.token, confirmed=True).error)
                    self.assertEqual(backend.writes, ['pause'])
                finally:
                    worker.close()
                    if worker._thread is not None:
                        worker._thread.join(5)
                        self.assertFalse(worker._thread.is_alive())

    def test_browse_worker_is_get_only_and_never_opens_operation_storage(self):
        for final_build in ('2026.10.24.0621', '2026.10.24.0622'):
            with self.subTest(final_build=final_build):
                opener = Opener([Response({'version': '2026.10.24.0621'}), Response([full()]),
                                 Response({'version': final_build})])
                stores = []
                worker = SeriesManagerWorker(CONFIG, None,
                    client_factory=lambda config: SeriesHTTP(config, opener=opener),
                    store_factory=lambda *args: stores.append(args))
                try:
                    for operation in ('list', 'status', 'details', 'prepare', 'adopt', 'rename', 'pause', 'resume', 'remove'):
                        self.assertFalse(worker.submit(operation))
                    self.assertFalse(worker.submit('browse', key='rule-A'))
                    self.assertTrue(worker.submit('browse'))
                    result = None
                    deadline = time.monotonic() + 5
                    while result is None and time.monotonic() < deadline:
                        result = worker.poll()
                        if result is None:
                            time.sleep(.002)
                    self.assertIsNotNone(result)
                    if final_build == '2026.10.24.0621':
                        self.assertEqual(result.rows, rule_rows([full()]))
                        self.assertEqual(result.browse_version, final_build)
                        self.assertIsNone(result.token)
                        self.assertIsNone(result.error)
                    else:
                        self.assertEqual((result.rows, result.error), ((), 'source'))
                        self.assertIsNone(result.browse_version)
                finally:
                    worker.close()
                    if worker._thread is not None:
                        worker._thread.join(5)
                        self.assertFalse(worker._thread.is_alive())
                self.assertEqual(stores, [])
                self.assertEqual([(r.method, r.full_url, r.data) for r in opener.requests],
                                 [('GET', CONFIG.origin+path, None)
                                  for path in ('/status', '/dvr/rules', '/status')])

    def test_close_during_write_persists_identity_and_no_owner_io_or_join(self):
        owner = threading.get_ident()
        with tempfile.TemporaryDirectory(prefix='series-manager-test-') as profile:
            backend = FakeBackend()
            ready, release = threading.Event(), threading.Event()
            def factory(path, binding):
                self.assertNotEqual(owner, threading.get_ident())
                store = SeriesManagerStore(path, binding)
                backend.store = store
                return store
            worker = SeriesManagerWorker(CONFIG, profile, client_factory=backend.client, store_factory=factory)
            def cleanup():
                worker.close()
                release.set()
                if worker._thread is not None:
                    worker._thread.join(5)
                    self.assertFalse(worker._thread.is_alive(), 'test worker teardown incomplete')
            def poll():
                deadline = time.monotonic()+5
                while time.monotonic() < deadline:
                    result = worker.poll()
                    if result is not None: return result
                    time.sleep(.002)
                self.fail('worker result timeout')
            try:
                self.assertTrue(worker.submit('details', key='rule-A'))
                view = poll()
                self.assertTrue(worker.submit('adopt', token=view.token, confirmed=True))
                poll()
                self.assertTrue(worker.submit('details', key='rule-A'))
                view = poll()
                def on_write(): ready.set(); release.wait(5)
                backend.on_write = on_write
                self.assertTrue(worker.submit('pause', token=view.token, confirmed=True))
                self.assertFalse(worker.submit('remove', token=view.token, confirmed=True))
                self.assertTrue(ready.wait(5))
            finally:
                cleanup()  # Always finish worker BEFORE TEMP deletion or fake restoration.
            root = decode(OperationStore.inspect(profile, Scope.SERIES).payload)
            self.assertEqual(root['history'][-1]['returned_id'], 'rule-A')
            self.assertEqual(root['history'][-1]['state'], 'complete')
            self.assertTrue(root['records'][0]['last']['Paused'])


class PassPermissionTests(unittest.TestCase):
    def setUp(self):
        # The owning integration adds the localized copy; inject deterministic copy here.
        override = patch('channels_dvr.ui_text.FALLBACK', dict(FALLBACK, dvr_operation_disabled='DVR writes off'))
        override.start()
        self.addCleanup(override.stop)

    def test_programme_transport_rechecks_the_exact_permission_after_final_proof(self):
        from unittest.mock import Mock
        from channels_dvr.pass_write_permissions import CREATE, REMOVE
        from channels_dvr.programme_pass_commands import ProgrammeCommand, ProgrammeError
        from channels_dvr.programme_pass_http import ProgrammePassClient

        for operation, key, independent in (('create', CREATE, REMOVE), ('remove', REMOVE, CREATE)):
            with self.subTest(operation=operation):
                enabled = {CREATE, REMOVE}
                permit = Mock(side_effect=lambda name: name in enabled)
                opener = Mock()
                client = ProgrammePassClient(CONFIG.origin, namespace=CONFIG.namespace,
                    expected_version=CONFIG.expected_version, opener=opener, write_allowed=permit)
                client._verified = True
                command = object.__new__(ProgrammeCommand)
                command.client, command.identity = client, 'rule-A'
                command.plan = SimpleNamespace(validate=lambda: None, body=lambda: {})
                command.admit = Mock(side_effect=lambda *_: enabled.remove(key))
                with self.assertRaises(ProgrammeError) as error:
                    client._send(operation, command=command, confirmed=True)
                self.assertEqual(error.exception.code, 'dvr_operation_disabled')
                self.assertIn(independent, enabled)
                command.admit.assert_called_once()
                permit.assert_called_once_with(key)
                opener.open.assert_not_called()

    def test_programme_read_only_preview_and_status_remain_with_writes_denied(self):
        from unittest.mock import Mock
        from channels_dvr.programme_pass_ui import ProgrammePassUI

        dialog = Mock()
        worker = Mock()
        config, scope, event = object(), object(), object()
        ui = ProgrammePassUI(assert_owner=lambda: None, dialog=lambda: dialog, profile=lambda: 'profile',
                              config=lambda: config, context=lambda: (scope, event, True),
                              worker_factory=lambda *_: worker, write_allowed=lambda key: False,
                              strings=dict(FALLBACK, dvr_operation_disabled='DVR writes off'))
        ui.request(prepare=True)
        dialog.ok.assert_called_once_with(FALLBACK['programme'], 'DVR writes off')
        worker.submit.assert_not_called()
        ui.request(prepare=False)
        worker.submit.assert_called_once_with('status', event=None)

    def test_series_worker_has_independent_create_change_and_remove_gates(self):
        from channels_dvr.pass_write_permissions import CHANGE, CREATE, REMOVE
        enabled = {CHANGE}
        worker = SeriesManagerWorker(CONFIG, '/unused', write_allowed=lambda key: key in enabled)
        for operation, permitted in [('create', False), ('rename', True), ('pause', True),
                                     ('resume', True), ('remove', False), ('adopt', True),
                                     ('refresh_consent', True)]:
            self.assertIs(worker._admit_dispatch(operation), permitted)
        self.assertFalse(worker.submit('create', confirmed=True))
        self.assertFalse(worker.submit('remove', confirmed=True))
        enabled.clear()
        self.assertFalse(worker._admit_dispatch('rename'))
        enabled.update({CREATE, REMOVE})
        self.assertTrue(worker._admit_dispatch('remove'))
        self.assertFalse(worker._admit_dispatch('pause'))
        worker.close()
        self.assertFalse(worker._admit_dispatch('create'))

    def test_series_ui_rechecks_removal_after_final_yes(self):
        from unittest.mock import Mock
        from channels_dvr.pass_write_permissions import CHANGE, REMOVE
        enabled = {CHANGE, REMOVE}
        row = rule_rows([full()])[0]
        worker = Mock()
        worker.poll.side_effect = [ManagerView('details', row=row, token='a'*64, actions=('remove', 'pause'))]
        dialog = Mock()
        dialog.select.return_value = 0  # Remove
        dialog.yesno.side_effect = lambda *a, **kw: (enabled.remove(REMOVE), True)[1]
        ui = SeriesManagerUI(assert_owner=lambda: None, dialog=lambda: dialog, profile=lambda: '/p',
                             config=lambda: CONFIG, selection=lambda: None, viewer=lambda *args: True,
                             strings=dict(FALLBACK, dvr_operation_disabled='DVR writes off'), default_no=10,
                             source_scope=lambda: None, worker_factory=lambda *args: worker,
                             write_allowed=lambda key: key in enabled)
        self.assertTrue(ui.request_dvr(row, lambda: True, lambda _: None, source_current=lambda: True))
        ui.poll()
        self.assertEqual([c.args[0] for c in worker.submit.call_args_list], ['details', 'abort'])
        self.assertIn(CHANGE, enabled)
        dialog.ok.assert_called_once_with(FALLBACK['series_manager'], 'DVR writes off')
