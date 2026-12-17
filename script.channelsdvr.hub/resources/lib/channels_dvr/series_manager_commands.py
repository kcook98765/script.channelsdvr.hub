"""Worker-confined general Series lifecycle. No SDK, implicit mutations or cleanup."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import secrets
import time

from . import series_contracts as contracts
from .series_models import RuleSnapshot, RuleRef, SparseMutationReply, SeriesContractError, canonical, text, pass_family
from .series_manager_models import (GeneralSeriesPlan, ScopedCreatePlan, ManagerView, ManagerError, TTL,
    rule_rows, associated_inactive, digest, need, EpisodePreview)
from .pass_preview import selected_series
from .models import Event
from .series_manager_store import encode


@dataclass(frozen=True, repr=False)
class Review:
    token: str = field(repr=False)
    at: float
    actual: str
    operation: str
    snapshot: RuleSnapshot | None = field(default=None, repr=False)
    plan: GeneralSeriesPlan | ScopedCreatePlan | None = field(default=None, repr=False)
    event: Event | None = field(default=None, repr=False)
    name: str | None = field(default=None, repr=False)
    drift: bool = False
    proposed: str | None = field(default=None, repr=False)
    team_query: str | None = field(default=None, repr=False)
    teams: tuple[tuple[str, str], ...] = field(default=(), repr=False)


SCOPE_BUILDS = frozenset({'2026.10.24.0621', '2026.12.10.1340'})


class SeriesManagerCommands:
    def __init__(self, config, store, client_factory, *, clock=time.time, admit_dispatch=None):
        self.config, self.store, self._factory, self._clock = config, store, client_factory, clock
        self._review: Review | None = None
        self._admit_dispatch = admit_dispatch
        self.dispatch_possible = False  # Ephemeral per execute; the durable gate stays in the store.

    def _client(self):
        client = self._factory(self.config)
        need(client.binding == self.store.binding, 'source')
        actual = self._status(client)
        return client, actual

    def _status(self, client):
        from .series_http import SourceStatusError
        request = self.store.status_challenge(self.config)
        try:
            actual = client.verify_status()
        except SourceStatusError as error:
            self.store.quarantine_status(request, error.refusal)
            raise
        return actual

    def _mutable(self):
        need(self.store.root is not None and not self.store.failed, 'storage')
        need(self.store.root['pending'] is None, 'pending')
        need(not self.store.root['blocked'] and not self.store.store.pending_reconciliation, 'pending')

    def status(self):
        self._review = None
        pending = self.store.root.get('pending')
        entry = self.store.root['history'][pending] if pending is not None else None
        disposition = self.store.reconcile(self.config, self._factory)
        if disposition != 'clear':
            return ManagerView('status', error='pending')
        # Only this exact read-only successor can clear the captured entry.
        if entry is not None and self.store.root['pending'] is None and entry['operation'] != 'adopt':
            return ManagerView('status', status_outcome='verified' if entry['dispatched'] else 'unsent')
        return ManagerView('status')

    def _fresh(self, client, key):
        rows = rule_rows(client.rules())
        selected = next((r for r in rows if r.key == key), None)
        need(selected is not None, 'stale')
        assert selected is not None
        named = client.rule_detail(key)
        need(named is not None and canonical(named) == selected.raw, 'stale')
        return selected

    def list(self):
        self._review = None
        client, actual = self._client()
        rows = rule_rows(client.rules())
        need(self._status(client) == actual, 'source')
        return ManagerView('list', rows=rows, provenances=tuple((r['id'], r['provenance']) for r in self.store.root['records']))

    def details(self, key):
        self._review = None
        need(not self.store.failed, 'storage')
        client, actual = self._client()
        row = self._fresh(client, key)
        need(self._status(client) == actual, 'source')
        record = self.store.record(key)
        actions: tuple[str, ...] = ()
        token = None
        activity_blocked = False
        blocked = (self.store.root['pending'] is not None or self.store.root['blocked']
                   or self.store.store.pending_reconciliation)
        raw = row.payload()
        family = pass_family(raw) if row.supported else None
        if self._family_available(family, raw, actual) and not blocked:
            snap = RuleSnapshot.parse(raw)
            drift = record is not None and canonical(record['last']) != row.raw
            if record is None:
                actions = ('adopt',)
            elif not record['removed']:
                if drift:
                    actions = ('refresh_consent',)
                else:
                    try:
                        associated_inactive(client.jobs(), client.public_jobs(), row.key, self._clock())
                    except ManagerError as error:
                        if error.code != 'activity':
                            raise
                        activity_blocked = True
                    need(self._status(client) == actual, 'source')
                    if not activity_blocked:
                        if family == 'series':
                            actions = ('rename', 'padding', 'resume' if raw['Paused'] else 'pause', 'remove')
                            if actual in SCOPE_BUILDS:
                                actions += ('scope',)
                        else:
                            actions = ('scope',)
            if actions:
                token = secrets.token_hex(32)
                self._review = Review(token, self._clock(), actual, 'details', snapshot=snap, drift=drift)
        return ManagerView('details', row=row, token=token, actions=actions,
                           provenance=record['provenance'] if record else None,
                           control_blocked=blocked, activity_blocked=activity_blocked)

    def prepare(self, event):
        self._review = None
        self._mutable()
        self.store.reserve('create')
        client, actual = self._client()
        series = selected_series(client.public_channels(), client.guide_window(event.start), self.config.namespace, event)
        plan = GeneralSeriesPlan(series, event.title)
        preview = client.preview(plan)
        # Full bounded provider rows, no time/channel/cardinality filters. Zero is valid.
        need(type(preview) is list and len(preview) <= 10000)
        for row in preview:
            need(type(row) is dict)
            canonical(row)
            need('SeriesID' not in row or row['SeriesID'] == series)
        preview_raw = encode(preview)
        need(len(preview_raw) <= 4194304)
        preview_json = preview_raw.decode('ascii')
        need(self._status(client) == actual, 'source')
        token = secrets.token_hex(32)
        self._review = Review(token, self._clock(), actual, 'create', plan=plan, event=event)
        return ManagerView('prepare', token=token, plan=plan, preview=preview_json, actions=('create',),
                           matches=tuple(EpisodePreview(i, canonical(row)) for i, row in enumerate(preview)), observed_at=int(self._clock()))

    def _family_available(self, family, raw, actual):
        return family == 'series' or (family in {'team','advanced'} and actual in SCOPE_BUILDS
                                      and raw['KeepOnly'] == '' and raw['KeepNum'] == 0)

    def _scope_channel(self, client, number):
        if number:
            channels = client.public_channels()
            need(type(channels) is list and all(type(row) is dict for row in channels), 'schema')
            matched = [row for row in channels if row.get('number') == number]
            need(len(matched) == 1 and matched[0].get('hidden', False) is False, 'unsupported')

    def scope_preview(self, *, token, new_only=None, channel=None, title=None):
        previous, self._review = self._review, None
        need(previous is not None and previous.operation == 'details' and previous.token == token
             and previous.snapshot is not None and not previous.drift, 'stale')
        need(0 <= self._clock() - previous.at <= TTL, 'expired')
        self._mutable()
        client, actual = self._client()
        need(actual == previous.actual and actual in SCOPE_BUILDS, 'source')
        identifier = previous.snapshot.payload()['ID']
        row = self._fresh(client, identifier)
        record = self.store.record(identifier)
        need(row.supported and row.raw == previous.snapshot._json and record is not None
             and not record['removed'] and canonical(record['last']) == row.raw, 'stale')
        original = previous.snapshot.payload()
        family = pass_family(original)
        old = original['EQ']
        need(self._family_available(family, original, actual), 'unsupported')
        if family == 'advanced':
            need(new_only is None and channel is None and title != old['Title'], 'unsupported')
            body = contracts.title_scope_payload(previous.snapshot, title)
        else:
            need(title is None, 'unsupported')
            need((new_only, channel) != (old.get('Tags') == 'New', old.get('Channel', '')), 'unchanged')
            body = contracts.scope_payload(previous.snapshot, new_only, channel)
        self._scope_channel(client, body['EQ'].get('Channel', ''))
        matches = client.preview_scope(body)
        need(type(matches) is list and len(matches) <= 10000, 'schema')
        for match in matches:
            need(type(match) is dict and ('SeriesID' not in old or 'SeriesID' not in match
                 or match['SeriesID'] == old['SeriesID']), 'schema')
            canonical(match)
        need(self._status(client) == actual, 'source')
        approved = secrets.token_hex(32)
        self._review = Review(approved, self._clock(), actual, 'scope_preview', snapshot=previous.snapshot,
                              proposed=canonical(body))
        result = (title, len(matches)) if family == 'advanced' else (new_only, channel, len(matches))
        return ManagerView('scope_preview', row=row, token=approved, scope=result)

    def _teams(self, client, query):
        from .team_picker import search_term, team_options
        return team_options(client.team_groups(search_term(query)))

    def team_search(self, *, query):
        self._review = None
        client, actual = self._client()
        need(actual in SCOPE_BUILDS, 'source')
        teams = self._teams(client, query)
        need(self._status(client) == actual, 'source')
        token = secrets.token_hex(32)
        self._review = Review(token, self._clock(), actual, 'team_search', team_query=query, teams=teams)
        return ManagerView('team_search', token=token, teams=teams)

    def prepare_scoped(self, *, family, name, match, new_only, channel, team_token=None):
        prior, self._review = self._review, None
        self._mutable()
        self.store.reserve('create')
        plan = ScopedCreatePlan(family, name, match, new_only, channel)
        client, actual = self._client()
        need(actual in SCOPE_BUILDS, 'source')
        query, selection = None, ()
        if team_token is not None:
            need(family == 'team' and prior is not None and prior.operation == 'team_search'
                 and prior.token == team_token and prior.actual == actual and prior.team_query is not None
                 and 0 <= self._clock() - prior.at <= TTL, 'stale')
            query = prior.team_query
            selection = tuple(row for row in prior.teams if row[0] == match)
            need(len(selection) == 1 and selection[0] in self._teams(client, query), 'stale')
        self._scope_channel(client, plan.channel)
        found = client.preview_scope(plan.body())
        need(type(found) is list and len(found) <= 10000, 'schema')
        for row in found:
            need(type(row) is dict, 'schema')
            canonical(row)
        need(self._status(client) == actual, 'source')
        token = secrets.token_hex(32)
        self._review = Review(token, self._clock(), actual, 'create_scoped', plan=plan,
                              team_query=query, teams=selection)
        return ManagerView('prepare_scoped', token=token, plan=plan, preview=str(len(found)), actions=('create',))

    def abort(self):
        self._review = None
        return ManagerView('abort')

    def execute(self, operation, *, token=None, confirmed=False, name=None, padding=None):
        self.dispatch_possible = False
        try:
            return self._execute(operation, token=token, confirmed=confirmed, name=name, padding=padding)
        except SeriesContractError as error:
            self.store.quarantine()
            raise ManagerError('stale' if error.code == 'stale_reference' else 'schema') from None
        except ManagerError as error:
            if error.code in {'schema', 'stale', 'source'} and self.store.root.get('pending') is not None:
                self.store.quarantine()
            raise

    def _execute(self, operation, *, token=None, confirmed=False, name=None, padding=None):
        need(padding is None or operation == 'padding', 'unsupported')
        review, self._review = self._review, None  # Consume once, including No/stale/failure.
        need(confirmed is True, 'consent')
        need(review is not None and token == review.token and type(token) is str, 'stale')
        assert review is not None
        now = self._clock()
        need(0 <= now - review.at <= TTL, 'expired')
        self._mutable()
        if operation == 'rename' and review.snapshot is not None:
            need(name != review.snapshot.payload()['Name'], 'unchanged')
        client, actual = self._client()
        need(actual == review.actual, 'source')
        before = None
        body = None
        if operation == 'create':
            if type(review.plan) is ScopedCreatePlan:
                need(review.operation == 'create_scoped' and actual in SCOPE_BUILDS, 'source')
                if review.team_query is not None:
                    need(len(review.teams) == 1 and review.teams[0] in self._teams(client, review.team_query), 'stale')
                self._scope_channel(client, review.plan.channel)
            else:
                need(review.operation == 'create' and type(review.plan) is GeneralSeriesPlan, 'stale')
                event = review.event
                need(event is not None, 'stale')
                assert event is not None
                series = selected_series(client.public_channels(), client.guide_window(event.start), self.config.namespace, event)
                need(GeneralSeriesPlan(series, event.title) == review.plan, 'stale')
            assert review.plan is not None
            body = review.plan.body()
            # No name/SeriesID duplicate ownership or immutable all-job assumption.
            self._before_ids = {r.key for r in rule_rows(client.rules())}
        else:
            need(review.operation == ('scope_preview' if operation == 'scope' else 'details')
                 and review.snapshot is not None, 'stale')
            assert review.snapshot is not None
            row = self._fresh(client, review.snapshot.payload()['ID'])
            need(row.supported, 'unsupported')
            raw = row.payload()
            family = pass_family(raw)
            need(self._family_available(family, raw, actual)
                 and (family == 'series' or operation in {'adopt','refresh_consent','scope'}), 'unsupported')
            before = RuleSnapshot.parse(raw)
            contracts.assert_fresh(RuleRef.from_snapshot(review.snapshot, client.binding), before, client.binding)
            record = self.store.record(row.key)
            if operation == 'adopt':
                need(record is None, 'consent')
            elif operation == 'refresh_consent':
                need(record is not None and not record['removed'] and review.drift, 'consent')
            else:
                need(record is not None and not record['removed'] and not review.drift, 'consent')
                need(canonical(record['last']) == before._json, 'stale')
                need(operation in {'rename', 'padding', 'pause', 'resume', 'remove', 'scope'}, 'unsupported')
                associated_inactive(client.jobs(), client.public_jobs(), row.key, self._clock())
                if operation == 'rename':
                    text(name, 4096)
                    body = contracts.rename_payload(RuleRef.from_snapshot(before, client.binding), before, client.binding, name)
                elif operation == 'padding':
                    # Reject invalid or unchanged input before burning intent.
                    need(type(padding) is dict and bool(padding) and set(padding) <= contracts.PADDING
                         and all(type(v) is int and -18000 <= v <= 18000 for v in padding.values()), 'unsupported')
                    need(any(before.payload()[k] != v for k, v in padding.items()), 'unchanged')
                    body = contracts.padding_payload(before, padding)
                elif operation == 'scope':
                    need(actual in SCOPE_BUILDS and review.proposed is not None, 'source')
                    body = contracts.validate_scope_payload(before, json.loads(review.proposed))
                    self._scope_channel(client, body['EQ'].get('Channel', ''))
                elif operation in {'pause', 'resume'}:
                    need(before.payload()['Paused'] is (operation == 'resume'), 'stale')
        need(self._status(client) == actual, 'source')
        need(0 <= self._clock() - review.at <= TTL, 'expired')
        if operation in {'adopt', 'refresh_consent'}:
            # Local consent is not Created and sends no mutation to the server.
            need(self._admit_dispatch is None or self._admit_dispatch(), 'dvr_operation_disabled')
            self.store.intent('adopt', token, before, None, actual)
            self.store.finish(before, 'adopted' if operation == 'adopt' else None)
            return ManagerView(operation)
        self.store.intent(operation, token, before, body, actual,
                          baseline_ids=sorted(self._before_ids) if operation == 'create' else None)
        # Recheck after storage latency. Failure leaves intent pending, never retryable.
        need(0 <= self._clock() - review.at <= TTL, 'expired')
        if before is not None:
            fresh = self._fresh(client, before.payload()['ID'])
            need(fresh.raw == before._json, 'stale')
            associated_inactive(client.jobs(), client.public_jobs(), fresh.key, self._clock())
            if operation == 'scope':
                self._scope_channel(client, body['EQ'].get('Channel', ''))
        elif type(review.plan) is ScopedCreatePlan:
            self._scope_channel(client, review.plan.channel)
            need({r.key for r in rule_rows(client.rules())} == self._before_ids, 'stale')
        else:
            assert type(review.plan) is GeneralSeriesPlan and review.event is not None
            series = selected_series(client.public_channels(), client.guide_window(review.event.start), self.config.namespace, review.event)
            need(series == review.plan.series_id, 'stale')
        need(self._status(client) == actual, 'source')
        need(0 <= self._clock() - review.at <= TTL, 'expired')
        self.dispatch_possible = True
        proof = self.store.dispatch(admit=self._admit_dispatch)
        try:
            need(0 <= self._clock() - review.at <= TTL, 'expired')
            reply = client.mutate(proof, capture=self.store.capture)
        except Exception:
            if self.store.mark_undispatched(proof):
                self.dispatch_possible = False
            raise
        if operation == 'create':
            need(type(reply) is dict, 'schema')
            key = reply.get('ID')
            need(key not in self._before_ids, 'stale')
            after = RuleSnapshot.parse(self._fresh(client, key).payload())
            contracts.validate_create(body, key, reply, after, client.binding, receipt_id=digest(body))
            need(self._status(client) == actual, 'source')
            self.store.finish(after, 'created')
        elif operation == 'remove':
            assert before is not None
            contracts.validate_remove_reply(reply, before)
            key = before.payload()['ID']
            need(all(r.key != key for r in rule_rows(client.rules())), 'stale')
            need(client.rule_detail(key) is None, 'stale')
            need(not associated_inactive(client.jobs(), client.public_jobs(), key, self._clock()), 'activity')
            need(self._status(client) == actual, 'source')
            self.store.finish()
        else:
            assert before is not None
            after = RuleSnapshot.parse(self._fresh(client, before.payload()['ID']).payload())
            contracts.validate_mutation(before, SparseMutationReply.parse(reply), after, operation,
                                        planned_name=name if operation == 'rename' else None,
                                        planned_body=body if operation in {'padding', 'scope'} else None)
            need(self._status(client) == actual, 'source')
            self.store.finish(after)
        return ManagerView(operation)
