"""Owner-only explicit DEV recording dialogs; worker owns HTTP and private I/O."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

import xbmcgui
import xbmcvfs

from .recordings_older import OlderRecordings
from .event_details_ui import event_start, frame_context, recording_scope, selected_text
from .guide_recording import RecordingAction, recording_action
from .models import Event, Job
from .pass_browser import display_text
from .pass_ui import PassPreviewUI, _programme_scope
from .recording_worker import RecordingResult, RecordingWorker
from .operation_storage import normalize_profile
from .ui_text import FALLBACK, text
from .dvr_write_controls import (GUIDE_RECORD_CANCEL, GUIDE_RECORD_CREATE, MANUAL_RECORD_CREATE, RECORD_CREATE,
                                 RECORD_CANCEL, PASS_CREATE, PASS_REMOVE)
from .kodi_compat import default_no_button
from .guide_pass_review import review_pass_cancellation
from .ui_operation_errors import error_message, state_label, uncertainty
from .ui_menu import command
from .ui_modal import dialog_for, guarded_confirmation
from .ui_routes import presentation_scope, route_fence


@dataclass(frozen=True)
class PaneRequest:
    operation: str
    event: Event
    anchor: object
    action: RecordingAction
    guide_current: Callable[[], bool] | None = None


@dataclass(frozen=True)
class ScheduledCancel:
    job: Job
    anchor: object


class RecordingUI:
    def _confirm_start(self, event):
        formatter = getattr(self.window, 'time_display', None)
        legacy = event_start(event)  # preserve the existing validation contract
        return formatter.stamp(event.start) if formatter else legacy

    def __init__(self, window) -> None:
        self.older = OlderRecordings(window)
        self.window = window
        self.worker: RecordingWorker | None = None
        self.control_touched = False  # conservative for the rest of this window
        self._prepare_context = None
        self._presentation = None
        self._pane_request = None
        self._owned_result = None
        self._scheduled_cancel: ScheduledCancel | None = None
        self._guide_input_claimed = False
        self.preview = PassPreviewUI(self)

    def t(self, key, **values):
        return text(getattr(self.window, 'strings', FALLBACK), key, **values)

    def _choose(self, heading, entries):
        captured = tuple(entries)
        return command(captured, dialog_for(self.window, xbmcgui).select(heading, [label for _, label in captured]))

    def _show(self, heading, body):
        try:
            return _programme_scope(self.window.path, heading, body,
                                     getattr(self.window, 'strings', FALLBACK), modal_owner=self.window) is True
        except Exception:
            self.close()
            dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('message_failed') + '\n' + self.t('controls_blocked'))
            return False

    def close(self) -> None:
        self.older.close()
        self._prepare_context = None
        self._pane_request = self._owned_result = None
        self._scheduled_cancel = None
        self._release_guide_input()
        self.preview.close()
        if self.worker is not None:
            self.worker.close()  # signal only; never RecordingCommand.close()
            self.worker = None

    def _release_guide_input(self):
        if self._guide_input_claimed:
            self.window._dispatcher.release_guide_recording_input()
            self._guide_input_claimed = False

    def _guide_key(self, key):
        if getattr(self.window, '_matrix_confirmation', False) is True:
            return GUIDE_RECORD_CREATE if key == RECORD_CREATE else GUIDE_RECORD_CANCEL
        return key

    def _claim_guide_input(self, key):
        w = self.window
        policy = w._dvr_write_policy
        grant = policy.guide_grant(key)
        input_current = w._dispatcher.capture_guide_recording_input() if grant is not None else None
        if input_current is None:
            return None
        self._guide_input_claimed = True
        return lambda: input_current() and policy.guide_grant(key) is grant

    def _current_config(self):
        w = self.window
        try:
            if (w._closed or w.transient_demo_mode is True or w._live_session is None or w._development_blocked is not None
                    or w.get_setting("development_metadata_enabled") is not True):
                return None
            config = w._saved_config()
            return config if config == w._development_config else None
        except (RuntimeError, AttributeError, TypeError, ValueError):
            return None

    def _get_worker(self):
        config = self._current_config()
        if self.worker is not None and config != self.worker.config:
            self.close()
        if config is None:
            dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('connect_first'))
            return None
        if self.worker is None:
            self.control_touched = True
            try:
                # Kodi Omega getAddonInfo('profile') + xbmcvfs.translatePath.
                # This only obtains the owned path; no filesystem I/O on owner.
                profile = normalize_profile(xbmcvfs.translatePath(self.window._addon.getAddonInfo("profile")))
                self.worker = RecordingWorker(config, profile, write_allowed=self.window._dvr_write_policy.allows)
            except Exception:
                dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('profile_blocked'))
                return None
        return self.worker

    def _programme_profile(self):
        """Lazy owner-only SDK path lookup, with no filesystem I/O."""
        self.window._dispatcher.assert_owner()
        profile = xbmcvfs.translatePath(self.window._addon.getAddonInfo("profile"))
        try:
            return normalize_profile(profile)
        except Exception:
            raise ValueError("profile_unavailable") from None

    def pane_action(self, event=None, *, allow_series=True):
        w = self.window
        if event is None:
            event = w.selected_indexed_event()
        session = w._live_session
        if session is None or not w.guide.event_action_allowed(event):
            return RecordingAction()
        now = w.utc_now()
        if event.start <= now:
            return RecordingAction()
        config = self._current_config()
        create_key, cancel_key = self._guide_key(RECORD_CREATE), self._guide_key(RECORD_CANCEL)
        if config is None or (create_key == GUIDE_RECORD_CREATE
                              and (w._route.parent is not None or w._guide_runtime._mode is not None)):
            return RecordingAction()
        data = w._current_data()
        jobs = None if data.loading or data.stale else session.jobs()
        owned = self._owned_result if self.worker is not None and self.worker.config == config else None
        action = recording_action(event, jobs, now,
                                  create_allowed=w._dvr_write_policy.allows(create_key), owned=owned)
        if (cancel_key == GUIDE_RECORD_CANCEL and action.job_id is not None
                and (owned is None or owned.event != event or owned.owned_job_id != action.job_id
                     or not owned.can_cancel)):
            return RecordingAction()
        if (allow_series and event is not None and event.facts.kind == 'series'
                and action.job_id is None and not action.reason and w._dvr_write_policy.allows(PASS_CREATE)):
            return replace(action, enabled=True)
        return action

    def request_pane(self):
        w = self.window
        w._dispatcher.assert_owner()
        if not w._owns_playback_foreground():
            return
        event = w.selected_indexed_event()
        action = self.pane_action(event)
        if event is None or not action.enabled:
            return
        create_key, cancel_key = self._guide_key(RECORD_CREATE), self._guide_key(RECORD_CANCEL)
        matrix = create_key == GUIDE_RECORD_CREATE
        if not matrix and event.facts.kind == 'series' and action.job_id is None and not action.reason:
            episode = self.pane_action(event, allow_series=False)
            options = []
            if episode.enabled and w.dvr_write_allowed(RECORD_CREATE):
                options.append(('episode', self.t('guide_record_this_episode')))
            if w.dvr_write_allowed(PASS_CREATE):
                options.append(('series', self.t('guide_record_series_pass')))
            if not options:
                return
            anchor, config = w._chrome.selection, self._current_config()
            dialog = dialog_for(w, xbmcgui)
            choice = command(tuple(options), dialog.select(
                self.t('recording'), [label for _, label in options], preselect=0))
            if (config is None or self._current_config() != config or not w._owns_playback_foreground()
                    or w.selected_indexed_event() is not event or not w._chrome.selection_current(anchor)):
                return
            if choice == 'series':
                if w.dvr_write_allowed(PASS_CREATE):
                    w._series_manager(xbmcgui).request(create_only=True)
                return
            if choice != 'episode' or not w.dvr_write_allowed(RECORD_CREATE):
                return
            action = self.pane_action(event, allow_series=False)
            if not action.enabled or action.job_id is not None or action.reason:
                return
        if action.reason and action.reason != 'guide_record_scope_unverified':
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t(action.reason))
            return
        if not matrix and review_pass_cancellation(w, xbmcgui, event, action, self._current_config()):
            return
        if action.job_id is not None and not w.dvr_write_allowed(cancel_key):
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('dvr_operation_disabled'))
            return
        operation = 'status' if action.job_id is not None or action.reason else 'prepare'
        if operation == 'prepare' and not w.dvr_write_allowed(create_key):
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('dvr_operation_disabled'))
            return
        if matrix and (self._guide_input_claimed or (operation == 'status' and action.job_id is None)):
            return
        worker = self._get_worker()
        if worker is None:
            return
        anchor = w._chrome.selection
        context = frame_context(w) if operation == 'prepare' else None
        admission = None
        options = {}
        if matrix:
            admission = self._claim_guide_input(create_key if operation == 'prepare' else cancel_key)
            if admission is None:
                return
            options['guide_current'] = admission
            if operation == 'status':
                options['job_id'] = action.job_id
        pane = PaneRequest(operation, event, anchor, action, admission)
        if matrix and (not self._pane_current(pane, worker) or self.pane_action(event) != action):
            self._release_guide_input()
            return
        if worker.submit(operation, event=event, **options):
            self._pane_request = pane
            self._prepare_context = context
            self._presentation = presentation_scope(w)
        else:
            self._release_guide_input()
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('pending_operation'))

    def request_pass_check(self):
        w = self.window
        w._dispatcher.assert_owner()
        event, anchor = w.selected_indexed_event(), w._chrome.selection
        config = self._current_config()
        if (event is None or anchor is None or config is None or event.facts.kind != 'series'
                or not w._owns_playback_foreground() or not w.dvr_write_allowed(PASS_REMOVE)):
            return
        action = self.pane_action(event)
        if not action.enabled or (action.job_id is None and action.reason != 'guide_record_scope_unverified'):
            return
        if review_pass_cancellation(w, xbmcgui, event, action, config):
            return
        if (self._current_config() == config and w._owns_playback_foreground()
                and w._chrome.selection_current(anchor) and w.selected_indexed_event() is event
                and self.pane_action(event) == action and w.dvr_write_allowed(PASS_REMOVE)):
            dialog_for(w, xbmcgui).ok(self.t('guide_pass_check'), self.t('guide_pass_not_verified'))

    def _pane_current(self, pane, worker):
        w = self.window
        return (self.worker is worker and self._current_config() == worker.config
                and w.view == 'Guide' and w._chrome.guide_region == 'pane' and w._owns_playback_foreground()
                and w._chrome.selection_current(pane.anchor)
                and w.selected_indexed_event() is pane.event
                and (pane.guide_current is None or (w._matrix_confirmation is True and pane.guide_current())))

    def _confirm_pane(self, heading, message, current):
        try:
            if self._guide_input_claimed:
                self.window._dispatcher.arm_guide_recording_input()
            confirm = guarded_confirmation(xbmcgui, dialog_for(self.window, xbmcgui), matrix_deny_repeat=True)
            return confirm is not None and current() and confirm(heading, message) is True and current()
        except Exception:
            return False

    def _pane_status(self, pane, worker, result):
        w = self.window
        if not self._pane_current(pane, worker):
            return
        dialog = dialog_for(w, xbmcgui)
        if pane.action.job_id is None:
            label = ('guide_record_cancel_available' if self.pane_action(pane.event).job_id is not None
                     else 'guide_record_scope_unverified')
            dialog.ok(self.t('recording'), self.t(label))
            return
        matrix = pane.guide_current is not None
        if (result.operation != 'status' or result.state != 'owned'
                or result.owned_job_id != pane.action.job_id
                or result.owned_airing != (pane.event.id, pane.event.start) or result.error
                or (matrix and (result.event != pane.event or result.owned_start != pane.event.start))):
            dialog.ok(self.t('recording'), self.t('guide_record_ownership_unverified'))
            return
        if not result.can_cancel:
            reason = result.cancel_ineligible_reason
            reasons = {'near_start', 'rule_job', 'active_job', 'detail_unqualified', 'detail_unavailable'}
            body = self.t('recording_ineligible')
            if reason in reasons:
                body += '\n' + self.t('cancel_reason', reason=self.t('cancel_' + reason))
            dialog.ok(self.t('recording'), body)
            return
        key = GUIDE_RECORD_CANCEL if matrix else RECORD_CANCEL
        if not w.dvr_write_allowed(key):
            dialog.ok(self.t('recording'), self.t('dvr_operation_disabled'))
            return
        def current():
            return (w.dvr_write_allowed(key) and self._pane_current(pane, worker)
                    and self.pane_action(pane.event) == pane.action)

        if not current():
            return
        try:
            message = self.t('guide_record_cancel_confirm',
                title=display_text(pane.event.title, 80, w.strings) or self.t('untitled'),
                start=self._confirm_start(pane.event))
            if matrix:
                message += '\n\n' + selected_text(w, pane.event)
        except Exception:
            return
        if self._confirm_pane(self.t('cancel_question'), message, current):
            options = {'guide_current': pane.guide_current} if matrix else {}
            if worker.submit('cancel', token=result.token, confirmed=True,
                             event=pane.event, job_id=pane.action.job_id, **options):
                self._pane_request = replace(pane, operation='cancel')
            else:
                dialog.ok(self.t('recording'), self.t('pending_operation'))

    def request(self, schedule: bool) -> None:
        w = self.window
        w._dispatcher.assert_owner()
        if schedule and not w._owns_playback_foreground():
            return
        if schedule and not w.dvr_write_allowed(RECORD_CREATE):
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('dvr_operation_disabled'))
            return
        event = w.selected_indexed_event() if w.view == "Guide" else None
        if not w.guide.event_action_allowed(event):
            event = None
        if schedule:
            data = w._current_data()
            if event is None or not data.can_browse or data.loading or data.stale or w._live_session.loading:
                dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('future_selection'))
                return
        worker = self._get_worker()
        if worker is None:
            return
        context = frame_context(w) if schedule else None
        if not worker.submit("prepare" if schedule else "status", event=event):
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('pending_operation'))
        else:
            self._presentation = presentation_scope(w)
            if schedule:
                self._prepare_context = context

    def request_manual(self, timer, channel, *, current) -> None:
        w = self.window
        w._dispatcher.assert_owner()
        if not current():
            return
        if not w.dvr_write_allowed(MANUAL_RECORD_CREATE):
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('dvr_operation_disabled'))
            return
        worker = self._get_worker()
        if worker is None or not current() or not w.dvr_write_allowed(MANUAL_RECORD_CREATE):
            return
        try:
            submitted = worker.submit("manual_schedule", timer=timer, channel=channel, confirmed=True)
        except Exception:
            self.close()
            return
        if submitted is True:
            self._presentation = presentation_scope(w)
        else:
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('pending_operation'))

    def scheduled_cancel_job(self):
        w, worker, receipt = self.window, self.worker, self._owned_result
        if (w.view != 'DVR' or w._dvr.child or w._dvr.passes or w._guide_runtime._mode is not None
                or worker is None or receipt is None or not receipt.can_cancel or receipt.owned_job_id is None
                or receipt.owned_job_id != w._dvr_selected or self._current_config() != worker.config
                or not w.dvr_write_allowed(RECORD_CANCEL)):
            return None
        data = w._current_data()
        if data.can_browse and not (data.loading or data.stale):
            matches = [job for job in data.items if job.id == receipt.owned_job_id]
            if len(matches) == 1 and matches[0].start == receipt.owned_start and matches[0].start > w.utc_now() + 35:
                return matches[0]
        return None

    def request_scheduled_cancel(self):
        w = self.window
        job, worker = self.scheduled_cancel_job(), self.worker
        if job is None or worker is None or not w._owns_playback_foreground():
            return
        if worker.submit('status'):
            self._presentation = presentation_scope(w)
            self._scheduled_cancel = ScheduledCancel(job, w._chrome.selection)
        else:
            dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('pending_operation'))

    def _scheduled_cancel_result(self, review, worker, result):
        w, job = self.window, review.job

        def current():
            return (self.worker is worker and self._current_config() == worker.config
                    and w._owns_playback_foreground() and w._chrome.selection_current(review.anchor))

        if not current():
            return
        if result.operation == 'cancel':
            if result.error or result.state in ('cancelled', 'cancel_unknown'):
                self._present(worker, result)
            return
        dialog = dialog_for(w, xbmcgui)
        if result.operation != 'status' or self.scheduled_cancel_job() is not job:
            dialog.ok(self.t('recording'), self.t('recording_ineligible'))
            return
        answer = dialog.yesno(self.t('cancel_question'), self.t('guide_record_cancel_confirm',
            title=display_text(job.title, 80, w.strings) or self.t('untitled'),
            start=w.time_display.stamp(job.start)), defaultbutton=default_no_button(xbmcgui))
        if answer is True and current() and self.scheduled_cancel_job() is job:
            if worker.submit('cancel', token=result.token, confirmed=True, job_id=job.id, job_start=job.start):
                self._scheduled_cancel = review
            else:
                dialog.ok(self.t('recording'), self.t('pending_operation'))

    def _prepared_current(self, worker: RecordingWorker | None, event) -> bool:
        if worker is None:
            return False
        return (self.worker is worker and not getattr(worker, '_closed', False)
                and self._current_config() == worker.config
                and self._prepare_context is not None
                and frame_context(self.window) == self._prepare_context
                and self.window.view == 'Guide' and self.window.guide.event_action_allowed(event)
                and self.window._owns_playback_foreground()
                and self.window.selected_indexed_event() is event)

    def poll(self) -> None:
        self.window._dispatcher.assert_owner()
        before = (self.window.repository.recordings if self.window.view == 'Recordings'
                  and self.window._live_session is not None else None)
        if self.older.poll():
            after = self.window.repository.recordings
            if before is not None and after is not before:
                # The archive worker swaps DTOs, not native rows. Fence input
                # and bind the exact replacement before painting or searching.
                route_fence(self.window, guide=False)
                self.window.library.update(after)
            self.window.render()
        self.preview.poll()
        worker = self.worker
        if worker is None:
            return
        if self._current_config() != worker.config:
            self.close()
            return
        result = worker.poll()
        if result is None or result.operation == "abort":
            return
        pane, self._pane_request = self._pane_request, None
        scheduled, self._scheduled_cancel = self._scheduled_cancel, None
        self._owned_result = result if result.state == 'owned' and result.error is None else None
        if self.window.view == 'DVR':
            self.window._paint_pending = True
        if self._presentation is not presentation_scope(self.window):
            self._release_guide_input()
            if result.operation == 'prepare':
                self._prepare_context = None
                if result.state == 'prepared' and not worker.submit('abort') and pane is None:
                    self.close()
            return
        if scheduled is not None:
            self._scheduled_cancel_result(scheduled, worker, result)
        elif pane is not None:
            if pane.operation == 'status':
                self._pane_status(pane, worker, result)
            elif pane.operation in ('schedule', 'cancel') and result.state in ('owned', 'cancelled') and not result.error:
                if self._pane_current(pane, worker):
                    if pane.operation == 'cancel':
                        if pane.guide_current is not None:
                            dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('cancelled_saved'))
                        else:
                            self._present(worker, result)
                    else:
                        dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('guide_record_saved'))
            elif self._pane_current(pane, worker) or result.state == 'prepared':
                self._present(worker, result, pane=pane)
        else:
            self._present(worker, result)
        if self._pane_request is None:
            self._release_guide_input()
        if result.operation == 'prepare':
            self._prepare_context = None
        if (self.window.view == 'Guide' and self.window._chrome.guide_region == 'pane'
                and self.window._owns_input()):
            self.window.render()

    def _present(self, worker: RecordingWorker, result: RecordingResult, *, pane=None) -> None:
        if result.state == "prepared" and result.error is None:
            if pane is not None and pane.guide_current is not None:
                self._present_matrix_prepare(worker, result, pane)
                return
            def current():
                if (not self._prepared_current(worker, result.event)
                        or (pane is not None and (not self._pane_current(pane, worker)
                            or self.pane_action(pane.event) != pane.action))):
                    return False
                channel = self.window.guide.channel(result.event.channel)
                reviewed = result.reviewed_channel
                return (channel is not None and reviewed is not None
                        and (channel.key, channel.number, channel.name, channel.source_name)
                        == (reviewed.key, reviewed.number, reviewed.name, reviewed.source_name))

            def discard():
                if not worker.submit('abort') and pane is None:
                    self.close()

            if not current():
                discard()
                if pane is None or self._pane_current(pane, worker):
                    dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('recording_selection_changed'))
                return
            assert result.event is not None
            try:
                if recording_scope(self.window, result.event) is not True:
                    raise RuntimeError('scope_unavailable')
            except Exception:
                if pane is None:
                    self.close()
                else:
                    discard()
                dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('recording_scope_failed'))
                return
            if not current():
                if pane is None:
                    self.close()
                else:
                    discard()
                return
            try:
                confirmed = dialog_for(self.window, xbmcgui).yesno(
                    self.t('schedule_question'), self.t('schedule_confirm',
                        title=display_text(result.event.title, 80, getattr(self.window, 'strings', FALLBACK)) or self.t('untitled'), start=self._confirm_start(result.event)),
                    defaultbutton=default_no_button(xbmcgui))
            except Exception:
                if pane is None:
                    self.close()
                else:
                    discard()
                return
            if not current():
                if pane is None:
                    self.close()
                else:
                    discard()
            elif confirmed is True and self.window.dvr_write_allowed(RECORD_CREATE):
                if worker.submit("schedule", event=result.event, token=result.token, confirmed=True):
                    if pane is not None:
                        self._pane_request = PaneRequest('schedule', pane.event, pane.anchor, pane.action)
                elif pane is None:
                    self.close()
            else:
                discard()
            return
        if result.error is not None:
            strings = getattr(self.window, 'strings', FALLBACK)
            dialog_for(self.window, xbmcgui).ok(self.t('recording'), self.t('error_status',
                message=error_message(result.error, strings, 'recording'), state=state_label(result.state, strings)))
            if result.error == "checkpoint_failed":
                return  # storage uncertainty never offers read/write follow-up actions
        if pane is not None:
            if result.state in {'create_unknown', 'cancel_unknown'}:
                dialog_for(self.window, xbmcgui).textviewer(self.t('outcome_unknown'), uncertainty(result.state,
                    getattr(self.window, 'strings', FALLBACK), 'recording'))
            return
        if result.state in {"create_unknown", "cancel_unknown"}:
            if not self._show(self.t('outcome_unknown'), uncertainty(result.state,
                    getattr(self.window, 'strings', FALLBACK), 'recording')):
                return
            if self.worker is not worker or self._current_config() != worker.config:
                self.close()
                return
            choice = self._choose(self.t('outcome_unknown'), (('status', self.t('status_read')),))
            if choice == 'status' and self.worker is worker and self._current_config() == worker.config:
                worker.submit("status")
        elif result.state == "owned" and result.can_cancel and result.error is None:
            if result.operation == "manual_schedule":
                dialog_for(self.window, xbmcgui).ok(self.t('manual_timer_heading'), self.t('manual_timer_saved'))
                if self.worker is not worker or self._presentation is not presentation_scope(self.window):
                    return
            entries = (('status', self.t('status_read')),)
            if (self.window.view != 'Settings' and self.window.dvr_write_allowed(RECORD_CANCEL)):
                entries = (('cancel', self.t('cancel_this')),) + entries
            choice = self._choose(self.t('recording_owned_heading'), entries)
            if choice == 'cancel':
                confirmed = dialog_for(self.window, xbmcgui).yesno(self.t('cancel_question'), self.t('cancel_confirm'))
                if (confirmed is True and self.worker is worker and self._current_config() == worker.config
                        and self.window.dvr_write_allowed(RECORD_CANCEL)):
                    worker.submit("cancel", token=result.token, confirmed=True)
                elif self._current_config() != worker.config:
                    self.close()
            elif choice == 'status' and self.worker is worker and self._current_config() == worker.config:
                worker.submit("status")
        elif result.state == "cancelled" and result.error is None:
            entries = (('history', self.t('archived_count', count=result.history_count)),)
            if default_no_button(xbmcgui) is not None:
                entries = (('rollover', self.t('rollover')), *entries)
            choice = self._choose(self.t('cancelled_saved'), entries)
            if choice == 'rollover' and self.worker is worker and self._current_config() == worker.config:
                confirmed = dialog_for(self.window, xbmcgui).yesno(
                    self.t('rollover_question'), self.t('rollover_confirm'))
                if self._current_config() != worker.config:
                    self.close()
                elif confirmed is True and self.worker is worker:
                    worker.submit("rollover", token=result.token, confirmed=True)
            elif choice == 'history' and self.worker is worker and self._current_config() == worker.config:
                self._show(self.t('recording_history'), self.t('recording_history_body', count=result.history_count))
        elif result.error is None:
            message = {'none': self.t('recording_ready' if result.history_count else 'recording_none'),
                       'owned': self.t('recording_ineligible')}
            reasons = {'near_start', 'rule_job', 'active_job', 'detail_unqualified', 'detail_unavailable'}
            reason = result.cancel_ineligible_reason
            body = message.get(result.state, self.t('saved_operation'))
            if result.state == 'owned' and reason in reasons:
                body += '\n' + self.t('cancel_reason', reason=self.t('cancel_' + reason))
            self._show(self.t('recording_status_title'), body + '\n' + self.t('archived_count', count=result.history_count))

    def _present_matrix_prepare(self, worker, result, pane):
        w = self.window

        def current():
            return (w.dvr_write_allowed(GUIDE_RECORD_CREATE)
                    and result.operation == 'prepare' and result.event is pane.event
                    and self._prepared_current(worker, result.event) and self._pane_current(pane, worker)
                    and self.pane_action(pane.event) == pane.action)

        message = None
        if current():
            try:
                message = self.t('schedule_confirm',
                    title=display_text(pane.event.title, 80, w.strings) or self.t('untitled'),
                    start=self._confirm_start(pane.event)) + '\n\n' + selected_text(w, pane.event)
            except Exception:
                dialog_for(w, xbmcgui).ok(self.t('recording'), self.t('recording_scope_failed'))
        if (message is not None and self._confirm_pane(self.t('schedule_question'), message, current)
                and worker.submit('schedule', event=pane.event, token=result.token, confirmed=True,
                                  guide_current=pane.guide_current)):
            self._pane_request = replace(pane, operation='schedule')
        else:
            worker.submit('abort')
