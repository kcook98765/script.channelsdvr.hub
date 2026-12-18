"""Dedicated serial recording worker; no Kodi, GUI callbacks or latest-wins writes.

One admitted operation/result at a time. close() only signals; an admitted write
may finish reconciliation/persistence, but no queued or later write is dispatched.
The blocking command close and journal release happen on this worker exclusively.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Condition, Thread
import time
from typing import Callable
from uuid import uuid4

from . import metadata_models as dto
from .live_loader import DevelopmentConfig, _default_client
from .models import Channel, ChannelKey, Event
from .manual_timer import ManualTimer
from .normalization import DataState
from .recording_commands import (
    MIN_LEAD, RecordingCommand, RecordingError, RecordingPlan, ensure_cancel_future,
    internal_jobs, public_jobs, require_server_binding,
)
from .recording_http import ChannelsRecordingClient
from .recording_journal import MAX_HISTORY, PrivateJournal, active_plan, journal_state
from .control_lifetime import ControlWorkerTicket
from .dvr_write_controls import GUIDE_RECORD_CANCEL, GUIDE_RECORD_CREATE, MANUAL_RECORD_CREATE, RECORD_CREATE, RECORD_CANCEL


_GUIDE_PERMISSIONS = {'prepare': GUIDE_RECORD_CREATE, 'schedule': GUIDE_RECORD_CREATE,
                      'status': GUIDE_RECORD_CANCEL, 'cancel': GUIDE_RECORD_CANCEL}


def _verified_version(status):
    if (type(status) is not dict or status.get('identity_verified') is not True
            or type(status.get('version')) is not str or not status['version']):
        raise RecordingError('schema_unqualified')
    return status['version']


def selected_plan(channels_payload, guide_payload, namespace: str, selected: Event,
                  now: float, *, strict_source=False) -> RecordingPlan:
    plan, _, _ = _selected_airing(channels_payload, guide_payload, namespace, selected, now,
                                  strict_source=strict_source)
    return plan


def _selected_airing(channels_payload, guide_payload, namespace, selected, now, *, strict_source,
                     compare_facts=False):
    """Exact full-key fresh join, station qualification, no raw-airing truncation."""
    if not selected.action_qualified or selected.channel.namespace != namespace:
        raise RecordingError("invalid_airing")
    all_channels = dto.public_channels(channels_payload, namespace, include_hidden=True)
    channels = dto.public_channels(channels_payload, namespace)
    events = dto.guide_window(guide_payload, all_channels.items, namespace, selected.start,
                              require_station=True)
    if (all_channels.state not in (DataState.READY, DataState.EMPTY)
            or channels.state not in (DataState.READY, DataState.EMPTY)
            or events.state not in (DataState.READY, DataState.EMPTY)):
        raise RecordingError("schema_unqualified")
    # As in metadata_repository._guide: validate all known, then select visible.
    visible_keys = {c.key for c in channels.items}
    matches = [e for e in events.items if e.channel in visible_keys and
               (e.channel, e.id, e.start) == (selected.channel, selected.id, selected.start)]
    if (len(matches) != 1 or matches[0] != selected
            or (compare_facts and matches[0].facts != selected.facts)):
        raise RecordingError("invalid_airing")  # stale title/end/description is a conflict too
    candidates = []
    for row in guide_payload:
        channel = row["Channel"]
        if (channel.get("DeviceID"), channel.get("ChannelID")) != (
                selected.channel.source_id, selected.channel.channel_id):
            continue
        for airing in row["Airings"]:
            if (airing.get("ProgramID"), airing.get("Time")) == (selected.id, selected.start):
                candidates.append((RecordingPlan.from_airing(airing, now=now), channel))
    # Even identical duplicate rows are ambiguous for writes; never first-wins.
    if len(candidates) != 1:
        raise RecordingError("schema_unqualified")
    plan, guide_channel = candidates[0]
    body = plan.body()
    if len(body["Channels"]) != 1:
        raise RecordingError("schema_unqualified")
    if strict_source:
        selector, = body["Channels"]
        # The wire selector is a number. Even a hidden alternate with that
        # number removes authority to use it on this route.
        if ([ch.key for ch in all_channels.items if ch.number == selector] != [selected.channel]
                or body['Airing'].get('DeviceID', selected.channel.source_id) != selected.channel.source_id
                or body['Airing'].get('ChannelID', selected.channel.channel_id) != selected.channel.channel_id):
            raise RecordingError('invalid_airing')
    return plan, guide_channel, channels.items


def _recording_client(config):
    return ChannelsRecordingClient(config.origin, namespace=config.namespace,
                                   expected_version=config.expected_version,
                                   timeout=5, request_budget=24)


@dataclass(frozen=True)
class RecordingResult:
    operation: str
    state: str
    token: int
    event: Event | None = field(default=None, repr=False)
    can_cancel: bool = False
    error: str | None = None
    history_count: int = 0
    cancel_ineligible_reason: str | None = None
    owned_job_id: str | None = field(default=None, repr=False)
    owned_airing: tuple[str, int] | None = field(default=None, repr=False)
    owned_start: int | None = None
    reviewed_channel: Channel | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _GuideReview:
    operation: str
    token: int
    event: Event
    job_id: str | None
    current: Callable[[], bool] = field(repr=False)
    version: str


@dataclass(frozen=True)
class _StockGuideReview:
    channel: Channel
    source_name: str  # Channel equality intentionally omits this display field.
    public_station: str | None
    guide_station: str | None
    guide_number: str | None
    version: str


def _numbered_history(history):
    """Preserve every receipt; persist positional legacy identity only on a write intent."""
    return [dict(receipt, lifecycle_seq=position) for position, receipt in enumerate(history, 1)]


class _SessionClient:
    """Fresh bounded transport per operation; immutable server binding and write gate."""
    def __init__(self, worker, client):
        self.worker, self.client = worker, client
        self.server_binding_sha256 = require_server_binding(client)

    def verify_status(self):
        return self.client.verify_status()

    def jobs(self):
        return self.client.jobs()

    def public_jobs(self):
        return self.client.public_jobs()

    def job_detail(self, job_id):
        return self.client.job_detail(job_id)

    def create_job(self, plan, *, confirmed):
        self.worker._check_open()  # admission boundary, no condition held over I/O
        if type(plan) is ManualTimer:
            self.worker._require_write(MANUAL_RECORD_CREATE)
            return self.client.create_manual_job(plan, confirmed=confirmed)
        self.worker._require_dispatch(RECORD_CREATE)
        return self.client.create_job(plan, confirmed=confirmed)

    def cancel_job(self, job_id, *, expected_start, confirmed):
        self.worker._check_open()
        active = self.worker._active
        # Only the current command's durable write-ahead cancellation can dispatch.
        # A history receipt can never supply cancellation authority, even though
        # its backend ID may legitimately equal the current command's returned ID.
        if (active is None or self.worker._command is None
                or active["command"] != self.worker._command.private_checkpoint()
                or active["command"]["state"] != "cancel_unknown"
                or active["command"]["returned_id"] != job_id
                or active["command"]["expected_start"] != expected_start
                or job_id in active["command"]["baseline_ids"]):
            raise RecordingError("ownership_unverified")
        self.worker._require_dispatch(RECORD_CANCEL)
        if "manual_timer" in active:
            self.client.require_manual_build()
        return self.client.cancel_job(job_id, expected_start=expected_start, confirmed=confirmed)


class RecordingWorker:
    def __init__(self, config: DevelopmentConfig, profile: str, *,
                 metadata_factory=_default_client, recording_factory=_recording_client,
                 journal_factory=PrivateJournal, clock=time.time, write_allowed=lambda key: True) -> None:
        self.config, self._profile = config, profile
        self._metadata_factory, self._recording_factory = metadata_factory, recording_factory
        self._journal_factory, self._clock = journal_factory, clock
        self._write_allowed = write_allowed
        self._condition = Condition()
        self._closed = False
        self._intent: tuple | None = None
        self._result: RecordingResult | None = None
        self._busy = False
        self._thread: Thread | None = None
        self._token = uuid4().int  # stale confirmations cannot alias after a window/worker reopen
        self._journal: PrivateJournal | None = None
        self._saved: dict | None = None
        self._client: _SessionClient | None = None
        self._command: RecordingCommand | None = None
        self._plan: RecordingPlan | ManualTimer | None = None
        self._event: Event | None = None
        self._active: dict | None = None
        self._history: list = []
        self._binding: str | None = None
        self._storage_failed = False
        self._rollover_token: int | None = None
        self._epoch = 0
        self._lifetime = ControlWorkerTicket()
        self._guide_review = self._guide_dispatch = None
        self._stock_review = self._stock_dispatch_version = None

    def submit(self, operation: str, *, event: Event | None = None, token: int = 0,
               confirmed: bool = False, timer: ManualTimer | None = None,
               channel: ChannelKey | None = None, job_id: str | None = None, job_start: int | None = None,
               guide_current=None) -> bool:
        if operation not in {"prepare", "abort", "schedule", "status", "cancel", "rollover", "manual_schedule"}:
            raise ValueError("unknown_recording_operation")
        try:
            if guide_current is not None:
                self._require_guide(operation, event, job_id, guide_current)
            elif operation in ('prepare', 'schedule', 'cancel'):
                self._require_write(RECORD_CANCEL if operation == 'cancel' else RECORD_CREATE)
        except RecordingError:
            return False
        with self._condition:
            if self._closed or self._busy or self._intent is not None or self._result is not None:
                return False
            self._intent = (operation, event, token, confirmed, timer, channel, job_id, job_start, guide_current)
            self._busy = True
            if self._thread is None:
                self._thread = Thread(target=self._run, name="channels-recording", daemon=True)
                self._thread.start()
            self._condition.notify()
            return True

    def poll(self) -> RecordingResult | None:
        with self._condition:
            result, self._result = self._result, None
            return result

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._intent = None
            self._result = None
            self._condition.notify()
            if self._thread is None:
                self._lifetime.finish()

    def _check_open(self) -> None:
        with self._condition:
            if self._closed:
                raise RecordingError("closed")
            if self._storage_failed:
                raise RecordingError("checkpoint_failed")

    def _poison_storage(self) -> None:
        if not self._storage_failed:
            self._storage_failed = True
            self._token += 1
            self._epoch += 1
            self._rollover_token = None

    def _storage(self) -> None:
        if self._storage_failed:
            raise RecordingError("checkpoint_failed")
        if self._journal is None:
            journal = self._journal_factory(self._profile)
            try:
                journal.acquire()
                saved = journal.load()
                active, history, binding = journal_state(saved)
            except Exception:
                self._poison_storage()
                journal.release()
                raise RecordingError("checkpoint_failed") from None
            self._journal, self._saved = journal, saved
            self._active, self._history, self._binding = active, history, binding

    def _transport(self) -> None:
        client = self._recording_factory(self.config)
        if self._binding is not None:
            require_server_binding(client, {"server_binding_sha256": self._binding})
        if self._client is None:
            self._client = _SessionClient(self, client)
        else:
            require_server_binding(client, {"server_binding_sha256": self._client.server_binding_sha256})
            self._client.client = client

    def _save(self, snapshot: dict) -> None:
        assert self._journal is not None and self._plan is not None
        active = {"command": snapshot}
        if type(self._plan) is ManualTimer:
            active["manual_timer"] = self._plan.checkpoint_data()
        else:
            active["airing"] = self._plan.body()["Airing"]
        if self._saved is not None and self._saved["version"] == 1:
            value = {"version": 1, **active}  # legacy status never migrates
        else:
            history = self._history
            if self._active is None or "lifecycle_seq" in self._active:
                # New reservation (including legacy idle) or already numbered active.
                # Legacy active status/cancel/close retain their original envelope.
                active["lifecycle_seq"] = len(history) + 1
                history = _numbered_history(history)
            if snapshot["state"] == "cancelled":
                active["terminal_at"] = (self._active or {}).get("terminal_at", self._clock())
            value = {"version": 2, "active": active, "history": history,
                     "server_binding_sha256": snapshot["server_binding_sha256"]}
        self._persist(value)

    def _checkpoint(self):
        epoch = self._epoch

        def save(snapshot):
            if epoch != self._epoch:
                raise RecordingError("closed")  # retired command cannot checkpoint a later cycle
            self._save(snapshot)

        return save

    def _persist(self, value: dict) -> None:
        if self._storage_failed:
            raise RecordingError("checkpoint_failed")
        assert self._journal is not None
        try:
            active, history, binding = journal_state(value)
            self._journal.save(value)
        except Exception:
            self._poison_storage()  # no retry or close-checkpoint after uncertain replace/fsync
            raise RecordingError("checkpoint_failed") from None
        self._saved, self._active = value, active
        self._history, self._binding = history, binding

    def _restore(self) -> None:
        if self._command is not None or self._active is None:
            return
        assert self._client is not None
        saved = self._active["command"]
        self._plan = active_plan(self._active, start=saved["expected_start"])
        # closed is a session dispatch guard, not revocation of durable ownership.
        # A new explicit session can reconcile, then confirm a first owned cancel.
        restored = dict(saved, closed=False)
        self._command = RecordingCommand.resume_for_reconciliation(
            self._client, self._plan, restored, clock=self._clock, checkpoint=self._checkpoint())

    def _require_write(self, key):
        if self._write_allowed(key) is not True:
            raise RecordingError('write_disabled')

    def _require_guide(self, operation, event, job_id, current):
        key = _GUIDE_PERMISSIONS.get(operation)
        if key is None or type(event) is not Event or not callable(current):
            raise RecordingError('confirmation_required')
        if key == GUIDE_RECORD_CANCEL and (type(job_id) is not str or not job_id):
            raise RecordingError('ownership_unverified')
        self._require_write(key)
        if current() is not True:
            raise RecordingError('confirmation_required')

    def _require_dispatch(self, key):
        if self._guide_dispatch is None:
            self._require_write(key)
            if key == RECORD_CREATE and self._stock_dispatch_version is not None:
                self._require_version(self._client.verify_status(), self._stock_dispatch_version)
                self._check_open()
                self._require_write(key)
            return
        review = self._guide_dispatch
        if key != (RECORD_CREATE if review.operation == 'schedule' else RECORD_CANCEL):
            raise RecordingError('write_disabled')
        self._require_guide(review.operation, review.event, review.job_id, review.current)
        if _verified_version(self._client.verify_status()) != review.version:
            raise RecordingError('ownership_unverified')
        self._check_open()
        self._require_guide(review.operation, review.event, review.job_id, review.current)

    @staticmethod
    def _require_version(status, version):
        if _verified_version(status) != version:
            raise RecordingError('identity_mismatch')

    def _read_guide(self, event, version):
        metadata = self._metadata_factory(self.config)
        status = metadata.verify_status()
        if version is not None and _verified_version(status) != version:
            raise RecordingError('ownership_unverified')
        self._check_open()
        channels = metadata.public_channels()
        self._check_open()
        guide = metadata.guide_window(event.start, duration=1800)
        self._check_open()
        return channels, guide

    def _fresh_stock_plan(self, event, version):
        channels, guide = self._read_guide(event, version)
        plan, guide_channel, visible = _selected_airing(
            channels, guide, self.config.namespace, event, self._clock(), strict_source=True, compare_facts=True)
        channel = next(row for row in visible if row.key == event.channel)
        raw = [row for row in channels if (row['source_id'], row['id']) == (channel.key.source_id, channel.key.channel_id)]
        number = guide_channel.get('Number')
        if len(raw) != 1 or (number is not None and number != channel.number):
            raise RecordingError('invalid_airing')
        return plan, _StockGuideReview(channel, channel.source_name, raw[0].get('station_id'),
                                       guide_channel.get('Station'), number, version)

    def _fresh_plan(self, event, *, version=None, cancelling=False):
        channels, guide = self._read_guide(event, version)
        now = self._clock()
        if cancelling:
            ensure_cancel_future(event.start, now, margin=35)
            # Reconstruct the saved airing independently of the create lead.
            now = event.start - MIN_LEAD
        return selected_plan(channels, guide, self.config.namespace, event, now, strict_source=version is not None)

    def _manual_schedule(self, timer, channel, confirmed):
        if confirmed is not True or type(timer) is not ManualTimer or type(channel) is not ChannelKey:
            raise RecordingError("confirmation_required")
        if self._active is not None or self._command is not None:
            raise RecordingError("duplicate_blocked")
        if channel.namespace != self.config.namespace:
            raise RecordingError("invalid_airing")
        metadata = self._metadata_factory(self.config)
        metadata.verify_status()
        self._check_open()
        raw = metadata.public_channels()
        channels = dto.public_channels(raw, self.config.namespace)
        if (channels.state is not DataState.READY
                or not any(c.key == channel and c.number == timer.channel for c in channels.items)
                or sum(type(row) is dict and row.get("number") == timer.channel for row in raw) != 1):
            raise RecordingError("invalid_airing")
        assert self._client is not None
        self._client.verify_status()
        self._client.client.require_manual_build()
        self._check_open()
        self._token += 1
        self._plan, self._event = timer, None
        self._command = RecordingCommand(
            self._client, timer, clock=self._clock, checkpoint=self._checkpoint(),
            baseline_check=timer.preflight, exact_receipt=True)
        try:
            return self._command.schedule(confirmed=True)
        finally:
            if self._command.state == "ready":
                self._command = self._plan = None  # no POST attempted or durable reservation

    def _execute(self, operation, event, token, confirmed, timer=None, channel=None,
                 job_id=None, job_start=None, guide_current=None) -> RecordingResult:
        self._check_open()
        review, self._guide_review = self._guide_review, None
        self._guide_dispatch = None
        stock_review, self._stock_review = self._stock_review, None
        self._stock_dispatch_version = None
        if isinstance(event, Event) and not event.action_qualified:
            raise RecordingError('invalid_airing')
        if guide_current is not None:
            self._require_guide(operation, event, job_id, guide_current)
            if job_start is not None:
                raise RecordingError('ownership_unverified')
            if operation in ('schedule', 'cancel'):
                if (confirmed is not True or review is None or review.token != token or token != self._token
                        or review.operation != operation or review.job_id != job_id
                        or review.event is not event or review.current is not guide_current):
                    raise RecordingError('confirmation_required')
        elif operation == 'manual_schedule':
            self._require_write(MANUAL_RECORD_CREATE)
        elif operation in ('prepare', 'schedule', 'cancel'):
            self._require_write(RECORD_CANCEL if operation == 'cancel' else RECORD_CREATE)
            if operation == 'schedule' and (stock_review is None or confirmed is not True
                    or token != self._token or event is not self._event):
                raise RecordingError('confirmation_required')
        if operation == "rollover" and (confirmed is not True or self._rollover_token is None
                                        or token != self._rollover_token):
            raise RecordingError("confirmation_required")  # no disk/network I/O
        self._storage()
        guard = getattr(self._journal, 'storage_guard', None)
        if guard is not None:
            guard(operation)  # Recovered/imported roots permit read-only status, not writes.
        self._transport()  # binding checked locally before ANY server I/O
        assert self._client is not None
        if operation == "rollover":
            return self._rollover()
        if operation == "prepare":
            if self._active is not None or self._command is not None:
                raise RecordingError("duplicate_blocked")
            self._plan = self._event = None
            self._token += 1  # invalidate any earlier preparation even if this one fails
            if not isinstance(event, Event):
                raise RecordingError("invalid_airing")
            version = _verified_version(self._client.verify_status())
            reviewed_channel = None
            if guide_current is not None:
                if set(internal_jobs(self._client.jobs())) != set(public_jobs(self._client.public_jobs())):
                    raise RecordingError('schema_unqualified')
                self._plan = self._fresh_plan(event, version=version)
                self._require_guide(operation, event, job_id, guide_current)
                self._guide_review = _GuideReview('schedule', self._token, event, None, guide_current, version)
            else:
                self._plan, self._stock_review = self._fresh_stock_plan(event, version)
                reviewed_channel = self._stock_review.channel
            self._event = event
            return RecordingResult(operation, "prepared", self._token, event, reviewed_channel=reviewed_channel)
        if operation == "abort":
            if self._active is None:
                self._plan = self._event = None
                self._token += 1
            return RecordingResult(operation, "aborted", self._token)
        if operation == "manual_schedule":
            state = self._manual_schedule(timer, channel, confirmed)
        elif operation == "schedule":
            if confirmed is not True or token != self._token or self._plan is None:
                raise RecordingError("confirmation_required")
            if self._active is not None or self._command is not None:
                raise RecordingError("duplicate_blocked")
            if guide_current is not None:
                self._validate_guide_commit(review)
            else:
                self._require_version(self._client.verify_status(), stock_review.version)
                plan, fresh_review = self._fresh_stock_plan(event, stock_review.version)
                if fresh_review != stock_review or plan.binding_sha256 != self._plan.binding_sha256:
                    raise RecordingError('invalid_airing')
                self._require_write(RECORD_CREATE)
                self._stock_dispatch_version = stock_review.version
            self._command = RecordingCommand(self._client, self._plan, clock=self._clock,
                                             checkpoint=self._checkpoint())
            # Durable reservation before even baseline reads; retained on all failures.
            self._save(self._command.private_checkpoint())
            self._check_open()
            state = self._command.schedule(confirmed=True)
        else:
            self._restore()
            if self._command is None:
                if operation == 'status' and getattr(self._journal, 'pending_reconciliation', False):
                    self._client.verify_status()
                    if set(internal_jobs(self._client.jobs())) != set(public_jobs(self._client.public_jobs())):
                        raise RecordingError('schema_unqualified')
                    self._storage_reconciled()
                return RecordingResult(operation, "none", self._token, history_count=len(self._history))
            status = self._client.verify_status()
            if operation == "cancel":
                if type(self._plan) is ManualTimer:
                    self._client.client.require_manual_build()
                if confirmed is not True or token != self._token:
                    raise RecordingError("confirmation_required")
                if job_id is not None or job_start is not None:
                    if job_id != self._command.private_checkpoint()['returned_id'] or job_id is None:
                        raise RecordingError("ownership_unverified")
                    body = self._plan.body()
                    if job_start is not None:
                        if event is not None or type(job_start) is not int or body['Time'] != job_start:
                            raise RecordingError("ownership_unverified")
                    elif (type(event) is not Event or type(self._plan) is not RecordingPlan
                            or event.channel.namespace != self.config.namespace
                            or (body['Airing'].get('ProgramID'), body['Airing'].get('Time')) != (event.id, event.start)
                            or (self._event is not None and self._event != event)):
                        raise RecordingError("ownership_unverified")
                if guide_current is not None:
                    self._validate_guide_commit(review)
                state = self._command.cancel_owned(confirmed=True)
            else:
                state = self._command.reconcile()
        assert self._command is not None and self._plan is not None
        can_cancel = state == "owned"
        reason = None
        requested_id, job_id = job_id, None
        if can_cancel:
            try:
                job_id = self._command.private_checkpoint()["returned_id"]
                ensure_cancel_future(self._plan.body()["Time"], self._clock(), margin=35)
                detail = self._client.job_detail(job_id)
                if type(detail) is not dict or detail.get("ID") != job_id or not self._plan.matches(detail):
                    reason = "detail_unqualified"
                elif detail.get("RuleID"):
                    reason = "rule_job"
                elif any(detail.get(key) not in (None, False, "", 0)
                         for key in ("FileID", "Recording", "Active", "Running", "Skipped", "Failed")):
                    reason = "active_job"
                if reason is None:
                    ensure_cancel_future(self._plan.body()["Time"], self._clock(), margin=35)
            except RecordingError as error:
                reason = error.code
            except Exception:
                reason = "detail_unavailable"  # never expose an exception body/path/ID
            can_cancel = reason is None
        if state == "cancelled":
            self._token += 1
            self._rollover_token = self._token
        if operation == 'status' and getattr(self._journal, 'pending_reconciliation', False):
            qualified = state == 'owned' and can_cancel
            if state == 'cancelled':
                # Same complete-list absence predicates as the existing rollover
                # guard; no receipt recognition alone clears a storage barrier.
                self._client.verify_status()
                internal = internal_jobs(self._client.jobs())
                public = public_jobs(self._client.public_jobs())
                identity = self._command.private_checkpoint()['returned_id']
                qualified = set(internal) == set(public) and identity not in internal and identity not in public
            if qualified:
                self._storage_reconciled()
            else:
                can_cancel = False
        owned_airing = None
        if state == 'owned' and type(self._plan) is RecordingPlan:
            body = self._plan.body()
            owned_airing = (body['Airing']['ProgramID'], body['Airing']['Time'])
        if (guide_current is not None and operation == 'status' and can_cancel
                and job_id == requested_id and self._event == event and owned_airing == (event.id, event.start)):
            version = _verified_version(status)
            self._require_guide_plan(event, version, cancelling=True)
            self._require_guide(operation, event, job_id, guide_current)
            self._token += 1
            self._guide_review = _GuideReview('cancel', self._token, event, job_id, guide_current, version)
        return RecordingResult(operation, state, self._token, self._event, can_cancel,
                               history_count=len(self._history), cancel_ineligible_reason=reason,
                               owned_job_id=job_id, owned_airing=owned_airing,
                               owned_start=self._plan.body()['Time'] if job_id is not None else None)

    def _validate_guide_commit(self, review):
        if self._event != review.event or _verified_version(self._client.verify_status()) != review.version:
            raise RecordingError('ownership_unverified')
        self._require_guide_plan(review.event, review.version, cancelling=review.operation == 'cancel')
        self._require_guide(review.operation, review.event, review.job_id, review.current)
        self._guide_dispatch = review

    def _require_guide_plan(self, event, version, *, cancelling):
        plan = self._fresh_plan(event, version=version, cancelling=cancelling)
        if plan.binding_sha256 != self._plan.binding_sha256:
            raise RecordingError('invalid_airing')

    def _storage_reconciled(self):
        assert self._journal is not None
        try:
            self._journal.reconciled()
        except Exception:
            self._poison_storage()
            raise RecordingError('checkpoint_failed') from None

    def _rollover(self) -> RecordingResult:
        """Archive only durable cancelled ownership, under the existing lifetime flock."""
        self._rollover_token = None
        active = self._active
        if active is None or active["command"]["state"] != "cancelled":
            raise RecordingError("ownership_unverified")
        if len(self._history) >= MAX_HISTORY:
            raise RecordingError("duplicate_blocked")  # retain ALL; never evict
        assert self._client is not None
        receipt = active["command"]
        identity = receipt["returned_id"]
        self._client.verify_status()
        internal = internal_jobs(self._client.jobs())
        public = public_jobs(self._client.public_jobs())
        if set(internal) != set(public):
            raise RecordingError("schema_unqualified")
        if identity in internal or identity in public:
            raise RecordingError("ownership_unverified")
        self._check_open()
        now = self._clock()
        archived = {key: receipt[key] for key in
                    ("returned_id", "server_binding_sha256", "binding_sha256", "expected_start")}
        archived.update(state="cancelled", lifecycle_seq=len(self._history) + 1,
                        terminal_at=active.get("terminal_at", now),
                        terminal_time_source="checkpoint" if "terminal_at" in active else "legacy_observed",
                        archived_at=now, proof={"checked_at": now, "status_verified": True,
                                               "internal_absent": True, "public_absent": True})
        # Detach BEFORE the atomic write, including its uncertain failure path.
        # The retired command's close callback must never overwrite the new envelope.
        self._command = self._plan = self._event = None
        self._epoch += 1
        self._token += 1
        self._persist({"version": 2, "active": None, "history": [*_numbered_history(self._history), archived],
                       "server_binding_sha256": self._binding})
        return RecordingResult("rollover", "none", self._token, history_count=len(self._history))

    def _run(self) -> None:
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._intent is not None)
                    if self._closed:
                        return
                    intent, self._intent = self._intent, None
                assert intent is not None
                try:
                    result = self._execute(*intent)
                except Exception as error:
                    code = error.code if isinstance(error, RecordingError) else "worker_error"
                    state = self._command.state if self._command else "blocked"
                    if self._storage_failed:
                        state, code = "blocked", "checkpoint_failed"
                    result = RecordingResult(intent[0], state, self._token, error=code,
                                             history_count=len(self._history))
                finally:
                    self._guide_dispatch = None
                    self._stock_dispatch_version = None
                with self._condition:
                    if not self._closed:
                        self._result = result
                    self._busy = False
        finally:
            try:
                if self._command is not None and self._saved is not None and not self._storage_failed:
                    try:
                        self._command.close()  # BLOCKING: only here, never on owner
                    except Exception:
                        pass  # retained write-ahead uncertainty; no cleanup/retry
            finally:
                if self._journal is not None:
                    try:
                        self._journal.release()
                    except Exception:
                        pass  # no raw filesystem paths in Kodi's exception log
                self._lifetime.finish()  # terminal close checkpoints and release are finished
