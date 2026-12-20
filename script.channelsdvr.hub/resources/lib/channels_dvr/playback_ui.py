"""Owner-only explicit Play orchestration; no profile, file or network I/O."""

from __future__ import annotations

from time import monotonic
from dataclasses import dataclass, field, replace
from uuid import uuid4

from . import guide_watch
from .live_inputstreams import ADAPTIVE_ID, FFMPEGDIRECT_ID, LABEL_PREFIX
from .models import ChannelKey
from .normalization import DataState
from .pass_browser import display_text
from .playback_descriptors import (DEFAULT_HLS_PLAYER, DEFAULT_LIVE_FORMAT, HLS_PLAYERS, LIVE_STREAM_FORMATS,
                                   LibraryRecording, LiveProviderScope, PlaybackDescriptor, PlaybackError,
                                   PlaybackSelection)
from .playback_worker import PlaybackResult, PlaybackWorker
from .ui_modal import guarded_confirmation
from .ui_text import text


_LIVE_INTENT_SECONDS = 300
_LIVE_FAILURE_MESSAGES = {
    'live_limit': 'live_read_limit',
    'timeout': 'live_read_timeout',
    'unsupported_build': 'live_read_build',
    'live_playlist_invalid': 'live_read_playlist',
    'live_identity_missing': 'live_read_identity_missing',
    'live_identity_conflict': 'live_read_identity_conflict',
    'live_route_missing': 'live_read_route_missing',
    'live_route_ambiguous': 'live_read_route_ambiguous',
}
_LIVE_REASONS = {
    'live_http': 'live_reason_http', 'live_transport': 'live_reason_transport',
    'live_representation': 'live_reason_representation', 'live_json': 'live_reason_json',
    'live_shape': 'live_reason_shape', 'live_limit': 'live_reason_limit',
    'timeout': 'live_reason_timeout', 'unsupported_build': 'live_reason_build',
    'live_playlist_invalid': 'live_reason_playlist', 'live_identity_missing': 'live_reason_identity_missing',
    'live_identity_conflict': 'live_reason_identity_conflict', 'live_route_missing': 'live_reason_route_missing',
    'live_route_ambiguous': 'live_reason_route_ambiguous', 'cancelled': 'live_result_cancelled',
}
_LIVE_TERMINAL = {
    'stopped_observed': 'live_terminal_stopped', 'ended_observed': 'live_terminal_ended',
    'error_observed': 'live_terminal_error',
}
_LIVE_HANDOFF = {
    'handoff': 'live_handoff_sent', 'handoff_unknown': 'live_handoff_unknown',
    'handoff_refused': 'live_handoff_refused', 'handoff_failed': 'live_handoff_preparation_failed',
}


@dataclass
class _LiveDiagnostic:
    session: object = field(repr=False)
    stream_format: str
    mode: str
    addon_id: str | None = None
    addon_status: str | None = None
    inputstream_changed: bool = False
    rechecking: bool = False
    verified: bool = False
    error: PlaybackError | None = None
    handoff: str | None = None
    av_started: bool = False
    terminal: str | None = None


@dataclass(frozen=True, eq=False)
class _LiveConsent:
    """One-use owner intent binding. Deliberately contains NO media descriptor/URL."""
    selection: PlaybackSelection
    attempt: str
    context: tuple = field(repr=False)
    binding: tuple = field(repr=False)
    expires_at: float
    source_pinned: bool
    display_label: str = field(repr=False)
    provider_scope: LiveProviderScope = field(repr=False)
    inputstream_state: tuple[str | None, int | None]


class PlaybackUI:
    def __init__(self, window, *, worker_factory=PlaybackWorker, player_factory=None, clock=monotonic):
        self.window = window
        self._factory = worker_factory
        self._player_factory = player_factory
        self._clock = clock
        self._binding = None
        self._epoch = 0
        self._pending: tuple[PlaybackSelection, str, tuple] | None = None
        self._source_choice = None
        self._live_consent: _LiveConsent | None = None
        self._authorizing_live = False
        self.worker = None
        self.player = None
        self._live_bookmark = None
        self.state = 'idle'
        self._error_stage = None
        self._live_diagnostic = None

    def _config(self):
        w = self.window
        session = w._live_session
        try:
            if (w._closed or w.transient_demo_mode or session is None
                    or w._development_blocked is not None
                    or w._guide_runtime._mode is not None
                    or w.get_setting('development_metadata_enabled') is not True):
                return None
            if session.loading:
                context = w._guide_runtime.context
                if (w.view != 'Guide' or context is None or context.view != 'Guide'
                        or context.session is not session):
                    return None
            config = w._saved_config()
        except Exception:
            return None
        return config if config == w._development_config else None

    def _source(self):
        config = self._config()
        live = self._live_diagnostic
        if live is not None and live.session is not self.window._live_session:
            self._live_diagnostic = None
        binding = None if config is None else (config, self.window._live_session,
            self.window._live_session._catalog_epoch)
        if binding != self._binding:
            self.cancel()
            if self._error_stage is not None:
                self._error_stage = None
                self.state = 'idle'
            if self.worker is not None:
                self.worker.close()
                self.worker = None
            self._binding = binding
            self._epoch += 1
        return config

    def selection(self, *, rebind=True, watch_key=None):
        w = self.window
        w._dispatcher.assert_owner()
        config = self._source() if rebind else self._config()
        if config is None:
            return None
        if w.view == 'Guide' and (w._live_session.loading or guide_watch.needs_channel_watch(w)):
            offer = guide_watch.offer(w)
            if offer is None:
                return None
            key = watch_key if watch_key is not None else w.guide.selection.channel
            channel = next((c for c in offer.channels if c.key == key), None)
            if channel is None or key.namespace != config.namespace:
                return None
            group = frozenset(c.key for c in offer.channels) if offer.grouped else None
            return self._live_selection(channel, require_source=True,
                                        expected_build=offer.catalog.version,
                                        expected_live_number=channel.number, expected_live_group=group)
        if watch_key is not None:
            return None  # A changed Guide authority cannot inherit a channel-only intent.
        if w.view == 'Search':
            indexed = w._search_ui.indexed_recording()
            if indexed is not None:
                record, _ = indexed
                binding = w._search_ui.record_index.current()
                if (binding is None or record.namespace != config.namespace or type(record.progress_program) is not str
                        or not record.progress_program.strip()):
                    return None
                try:
                    identity = LibraryRecording.selected(record)
                except PlaybackError:
                    return None
                return PlaybackSelection('recording', identity, self._epoch,
                    display_text(record.title, 512, w.strings) or w.t('untitled'),
                    partial=True, expected_build=binding[2])
        if w.view in ('Guide', 'Search') and getattr(w._guide_runtime, 'cached_display', False):
            return None
        data = w._current_data()
        # A gap in a source-specific row can identify a live channel even when
        # the accepted Guide window is empty. Merged rows still need an airing
        # that binds the source or a switch to an exact Guide source.
        exact_gap = (w.view == 'Guide' and w.guide.group_numbers and not w.guide.by_number
                     and w.guide.selection.event_id is None)
        if (not (data.can_browse or exact_gap and data.state is DataState.EMPTY)
                or data.loading or data.updated_at is None
                or data.state not in (DataState.READY, DataState.EMPTY)
                and not (w.view == 'Recordings' and data.state is DataState.PARTIAL)):
            return None
        # Accepted selections are read hints only. Partial snapshots are
        # always marked stale by SnapshotCache; age alone grants no authority.
        # Playback revalidates exact ID, programme and provenance after selection.
        if w.view in ('Guide', 'Search'):
            if not w._guide_runtime.ready:
                return None
            if w.view == 'Guide':
                channel = w.guide.watch_channel()
            else:
                event = w._selected_search_event()
                channel = w.guide.channel(event.channel) if event is not None else None
            if channel is None:
                return None
            key = channel.key
            if type(key) is not ChannelKey or key.namespace != config.namespace:
                return None
            return self._live_selection(channel, require_source=exact_gap or len(w.guide.members(key)) > 1)
        if w.view == 'Recordings':
            partial = data.state is DataState.PARTIAL
            if (data.state not in (DataState.READY, DataState.PARTIAL)
                    or (w.library.mode == 'Continue' and (data.loading or data.stale or partial))):
                return None
            record = w.library.selected_recording()
            if (record is None or record.namespace != config.namespace or partial
                    and (type(record.progress_program) is not str or not record.progress_program.strip())):
                return None
            # Current accepted internal-file membership is a read hint, not URL
            # authority, even with unknown origin or aged display metadata. The
            # worker must freshly qualify this exact ID in fixed recordings.
            if record not in data.items:
                return None
            try:
                identity = LibraryRecording.selected(record)
            except PlaybackError:
                return None
            return PlaybackSelection('recording', identity, self._epoch,
                                     display_text(record.title, 512, w.strings) or w.t('untitled'),
                                     partial=partial)
        return None

    def _live_selection(self, channel, *, require_source, **catalog_checks):
        # Past/future programme identifiers never become catch-up/startover IDs.
        w = self.window
        stream_format = self._choice('live_stream_format', LIVE_STREAM_FORMATS, DEFAULT_LIVE_FORMAT)
        hls_player = DEFAULT_HLS_PLAYER
        if stream_format == 'hls':
            hls_player = self._choice('live_hls_player', HLS_PLAYERS, DEFAULT_HLS_PLAYER)
        if stream_format is None or hls_player is None:
            return None
        return PlaybackSelection('live', channel.key, self._epoch,
            display_text(channel.number + ' ' + channel.name, 512, w.strings) or w.t('untitled'),
            require_source=stream_format == 'hls' or require_source,
            live_format=stream_format, live_hls_player=hls_player,
            live_timeshift=stream_format == 'ts' and self._preference('live_timeshift'),
            live_hls_start_oldest=(stream_format == 'hls' and hls_player == DEFAULT_HLS_PLAYER
                                   and self._preference('live_hls_start_oldest')), **catalog_checks)

    def menu_label(self):
        # A view label is presentation, not selection/connection admission.
        self.window._dispatcher.assert_owner()
        w = self.window
        if w.view == 'Search' and w._search_ui.indexed_recording() is not None:
            return 'play_recording'
        return 'play_live' if w.view in ('Guide', 'Search') else 'play_recording'

    def _preference(self, key):
        try:
            return self.window.get_setting(key) is True
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def _live_review_preference(self):
        try:
            value = self.window.get_setting('ShowDeveloperTools')
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None
        return value if type(value) is bool else None

    def _choice(self, key, options, default):
        try:
            value = self.window.get_setting(key)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None
        if type(value) is not str:
            return None
        if value == '':
            return default
        return value if value in options else None

    def _recordings_root(self):
        try:
            if self.window.get_setting('recording_playback_method') == 'direct_file':
                root = self.window.get_setting('recordings_root')
                if type(root) is str and root.strip():
                    return root
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
        return ''

    def request(self, gui, *, resume=False):
        self.window._dispatcher.assert_owner()
        if not self.window._owns_playback_foreground():
            return
        self.cancel()  # a new explicit command always revokes earlier one-use consent
        self._detach_player()  # new attempt cannot sample or publish the old one
        self._error_stage = None
        selection = self.selection()
        self._live_diagnostic = None
        if selection is not None and selection.kind == 'live':
            if selection.uses_adaptive:
                addon_id = ADAPTIVE_ID
                mode = 'adaptive_mode_oldest' if selection.live_hls_start_oldest else 'adaptive_mode'
            elif selection.live_timeshift:
                addon_id, mode = FFMPEGDIRECT_ID, 'timeshift_local'
            else:
                addon_id, mode = None, 'timeshift_standard'
            self._live_diagnostic = _LiveDiagnostic(self.window._live_session, selection.live_format, mode, addon_id)
        if selection is None or (resume and (selection.kind != 'recording' or selection.partial)):
            self.state = 'selection_unavailable'
            gui.Dialog().ok(self.window.t('playback'), self.window.t('play_read_hint_required'))
            return
        offer = guide_watch.offer(self.window) if selection.expected_live_number is not None else None
        if selection.expected_live_number is not None and offer is None:
            return
        receipt = offer.catalog if offer is not None else self._playback_receipt(selection)
        if receipt is None:
            return
        review = self._live_review_preference() if selection.kind == 'live' else False
        if review is None:
            self.state = 'selection_unavailable'
            return
        w = self.window
        context = (w.view, receipt, w._dispatcher.capture_playback_input(), review, offer)
        if selection.kind == 'live':
            runtime = w._guide_runtime
            runtime.note_input()
            # An in-flight archive page can stop between reads. A page already
            # published stays leased, and committed disk data remains readable.
            page = runtime.context
            if w.view == 'Guide' and page is not None and page.archive is not None and runtime.result is None:
                w._metadata_loader.cancel_index(page.receipt.ticket)
        if offer is not None and len(offer.channels) > 1:
            self._source_choice = (selection, context)
            self.state = 'choosing_live_source'
        else:
            self._submit(replace(selection, resume=resume), context)

    def _playback_receipt(self, selection):
        w = self.window
        if w.view == 'Search' and selection.kind == 'recording':
            indexed = w._search_ui.indexed_recording()
            return indexed[1] if indexed is not None else None
        return w._current_data().items

    def _submit(self, selection, context):
        if self.worker is None:
            assert self._binding is not None
            self.worker = self._factory(self._binding[0])
        token = str(uuid4())
        root = self._recordings_root() if selection.kind == 'recording' else ''
        if self.worker.submit(selection, token, recordings_root=root):
            self._pending = (selection, token, context)
            self.state = 'preparing'
        else:
            self.window._dispatcher.cancel_playback_input(context[2])
            self.state = 'prepare_refused'

    @property
    def live_pending(self):
        return (self._source_choice is not None
                or self._pending is not None and self._pending[0].kind == 'live')

    def cancel(self, *, keep_input=False):
        if self._source_choice is not None:
            self.window._dispatcher.cancel_playback_input(self._source_choice[1][2])
            self._source_choice = None
        if self._pending is not None and not keep_input:
            self.window._dispatcher.cancel_playback_input(self._pending[2][2])
        if self.worker is not None:
            self.worker.cancel()
        self._pending = None
        self._live_consent = None

    def _current(self, pending):
        if self._pending is not pending or pending is None:
            return False
        selection, _, context = pending
        current = self._context_current(selection, context)
        return self._pending is pending and current

    def _context_current(self, selection, context):
        w = self.window
        offer = context[4]
        current = self.selection(watch_key=selection.identity if offer is not None else None)
        if (current != replace(selection, resume=False) or not w._dispatcher.playback_input_current(context[2])
                or w.view != context[0]):
            return False
        if offer is not None:
            if guide_watch.offer(w) != offer:
                return False
        elif self._playback_receipt(selection) is not context[1]:
            return False
        if selection.kind == 'live' and self._live_review_preference() is not context[3]:
            return False
        return w._owns_playback_foreground()

    def _choose_guide_source(self, gui):
        w = self.window
        choice = self._source_choice
        selection, context = choice
        lease, offer = context[2], context[4]
        if not self._context_current(selection, context) or not w._dispatcher.arm_live_review(lease):
            if self._source_choice is choice:
                self.cancel()
                self.state = 'selection_changed'
            return
        labels = [w.t('timeshift_cancel')]
        for channel in offer.channels:
            name = display_text(channel.number + ' ' + channel.name, 80, w.strings) or w.t('untitled')
            source = offer.catalog.projection.source_label(channel.key)
            labels.append(w.t('guide_source_group', group=name, source=source))
        self._authorizing_live = True
        try:
            answer = gui.Dialog().select(w.t('live_choose_source'), labels, preselect=0)
        except Exception:
            answer = None
        finally:
            self._authorizing_live = False
        if self._source_choice is not choice:
            return
        if (type(answer) is not int or not 1 <= answer <= len(offer.channels)
                or not self._context_current(selection, context)):
            if self._source_choice is choice:
                self.cancel()
                self.state = 'cancelled'
            return
        selected = self.selection(watch_key=offer.channels[answer-1].key)
        if self._source_choice is choice and selected is not None:
            self._source_choice = None
            self._submit(selected, context)

    def _fresh(self, descriptor):
        return (type(descriptor.prepared_at) in (int, float)
                and 0 <= self._clock() - descriptor.prepared_at <= 30)

    def _consent_matches(self, consent, pending):
        return (type(consent) is _LiveConsent and pending is not None
                and self._live_consent is consent and consent.binding is self._binding
                and consent.selection == pending[0] and consent.attempt == pending[1]
                and consent.context is pending[2] and self._current(pending))

    def _inputstream_state(self, live):
        if live.addon_id is None:
            return None, None
        status = self.window._inputstream_status(live.addon_id)
        major = None
        if live.addon_id == ADAPTIVE_ID and status == 'enabled':
            major = self.window._kodi_major()
            if major is None:
                status = 'version_unknown'
        live.addon_status = status
        return status, major

    def _same_inputstream(self, expected, live):
        live.inputstream_changed = self._inputstream_state(live) != expected
        return not live.inputstream_changed

    def _authorize_live(self, gui, pending: tuple[PlaybackSelection, str, tuple], descriptor,
                        display_label: str, provider_scope: LiveProviderScope, live: _LiveDiagnostic):
        """Bind explicit Watch (and any required approval) to a fresh second read."""
        w = self.window
        selection, _, context = pending
        review = context[3]
        self._authorizing_live = True
        try:
            heading = w.t('play_live')
            if not self._current(pending):
                if self._pending is pending:
                    self.cancel()
                    self.state = 'selection_changed'
                return
            if not self._fresh(descriptor):
                self.cancel()
                self.state = 'expired'
                return
            if not w._dispatcher.arm_live_review(context[2]):
                self.cancel()
                self.state = 'selection_changed'
                return
            inputstream_state = self._inputstream_state(live)
            if not self._current(pending):
                if self._pending is pending:
                    self.cancel()
                    self.state = 'selection_changed'
                return
            if live.addon_status not in (None, 'enabled'):
                if live.addon_id == ADAPTIVE_ID:
                    self.cancel()
                    self.state = 'adaptive_unavailable'
                    gui.Dialog().ok(heading, w.t('adaptive_' + live.addon_status) + '\n' + w.t('adaptive_watch_help'))
                    return
                if not self._choose_standard(gui, pending, descriptor, gui.Dialog(), live, inputstream_state):
                    return
            confirmed = True
            if review:
                confirm = guarded_confirmation(gui, gui.Dialog())
                if not self._current(pending):
                    if self._pending is pending:
                        self.cancel()
                        self.state = 'selection_changed'
                    return
                if not self._fresh(descriptor):
                    self.cancel()
                    self.state = 'expired'
                    return
                if confirm is None:
                    self.cancel()
                    self.state = 'confirmation_failed'
                    return
                scope = w.t('play_source_pin' if descriptor.source_pinned else 'play_source_any')
                mode = {
                    'adaptive_mode': 'hls_player_adaptive',
                    'adaptive_mode_oldest': 'adaptive_mode_oldest_short',
                    'timeshift_fallback_mode': 'timeshift_standard',
                }.get(live.mode, live.mode)
                format_label = 'live_review_ts' if selection.live_format == 'ts' else 'live_format_hls'
                body = w.t('play_live_confirm',
                           channel=display_text(display_label, 36, w.strings) or w.t('untitled'),
                           format=w.t(format_label),
                           source=scope, mode=w.t(mode))
                confirmed = confirm(heading, body)
            current = confirmed is True and self._current(pending)
            if current and live.addon_id is not None:
                if not self._same_inputstream(inputstream_state, live):
                    self._cancel_changed_inputstream(gui, pending, live)
                    return
                current = self._current(pending)
        except Exception:
            if self._pending is pending:
                self.cancel()
                self.state = 'confirmation_failed' if review else 'authorization_failed'
            return
        finally:
            self._authorizing_live = False
        # Do not cancel a newer explicitly requested intent from a reentrant modal.
        if self._pending is not pending:
            return
        if not current:
            self.cancel()
            self.state = 'cancelled'
            return
        if not review and not self._fresh(descriptor):
            self.cancel()
            self.state = 'expired'
            return
        assert self.worker is not None and self._binding is not None
        attempt = str(uuid4())
        consent = _LiveConsent(selection, attempt, context, self._binding,
                                self._clock() + _LIVE_INTENT_SECONDS, descriptor.source_pinned,
                                display_label, provider_scope, inputstream_state)
        if self._live_diagnostic is not None:
            self._live_diagnostic.rechecking = True
            self._live_diagnostic.verified = False
        # Same serial worker, NEW client/attempt, original input lease. No GUI post
        # and no old URL/descriptor is carried into the fresh post-consent read.
        try:
            submitted = self.worker.submit(selection, attempt) is True
        except Exception:
            submitted = False
        if submitted:
            self._live_consent = consent
            self._pending = (selection, attempt, context)
            self.state = 'rechecking_live'
        else:
            self.cancel()
            self.state = 'recheck_failed'

    def _choose_standard(self, gui, pending, descriptor, dialog, live, expected):
        answer = dialog.select(self.window.t('timeshift_' + live.addon_status),
                               [self.window.t('timeshift_cancel'), self.window.t('timeshift_fallback')],
                               preselect=0)
        if self._pending is not pending:
            return False
        if (type(answer) is not int or answer != 1 or not self._current(pending)
                or not self._fresh(descriptor)):
            self.cancel()
            self.state = 'cancelled'
            return False
        if not self._same_inputstream(expected, live):
            self._cancel_changed_inputstream(gui, pending, live)
            return False
        if not self._current(pending):
            if self._pending is pending:
                self.cancel()
                self.state = 'selection_changed'
            return False
        live.mode = 'timeshift_fallback_mode'
        return True

    def _cancel_changed_inputstream(self, gui, pending, live):
        if self._pending is pending:
            self.cancel()
            prefix = LABEL_PREFIX[live.addon_id]
            self.state = prefix + '_changed'
            gui.Dialog().ok(self.window.t('playback'), self.window.t(prefix + '_retry_watch'))

    def poll(self, gui):
        w = self.window
        w._dispatcher.assert_owner()
        if w._closed or self._authorizing_live:
            return
        self._source()
        if self._source_choice is not None:
            self._choose_guide_source(gui)
            return
        pending = self._pending
        consent = self._live_consent
        if consent is not None:
            if type(consent) is not _LiveConsent:
                self.cancel()
                self.state = 'consent_invalid'
                return
            if self._clock() >= consent.expires_at:
                self.cancel()
                self.state = 'consent_expired'
                gui.Dialog().ok(w.t('playback'), w.t('live_consent_expired'))
                return
            if not self._consent_matches(consent, pending):
                self.cancel()
                self.state = 'selection_changed'
                return
        if pending is not None and not self._current(pending):
            self.cancel()
            self.state = 'selection_changed'
        result = self.worker.poll() if self.worker is not None else None
        if result is not None and pending is not None and self._current(pending):
            selection, token, _ = pending
            live = self._live_diagnostic if selection.kind == 'live' else None
            if type(result) is not PlaybackResult:
                self.cancel()
                self.state = 'metadata_rejected'
                return
            if result.attempt != token or result.selection != selection:
                return
            descriptor = result.descriptor
            if (result.error is not None or descriptor is None):
                self.cancel()
                error = PlaybackError(result.error, result.error_stage, http_status=result.http_status)
                self.state = error.code
                self._error_stage = error.stage
                key = _LIVE_FAILURE_MESSAGES.get(error.code) if selection.kind == 'live' else None
                if live is not None:
                    live.error = error
                if key is not None and error.stage is not None:
                    message = w.t(key, endpoint=w.t('live_stage_' + error.stage))
                elif live is not None:
                    message = w.t('live_read_failure', failure=self._live_failure(live))
                else:
                    message = w.t('resume_unavailable' if self.state == 'resume_unavailable' else 'play_failed')
                gui.Dialog().ok(w.t('playback'), message)
                return
            if (type(descriptor) is not PlaybackDescriptor or descriptor.selection != selection
                    or descriptor.attempt != token):
                self.cancel()
                self.state = 'metadata_rejected'
                return
            if type(descriptor.source_pinned) is not bool:
                self.cancel()
                self.state = 'metadata_rejected'
                return
            if not self._fresh(descriptor):
                self.cancel()
                self.state = 'expired'
                return
            if selection.kind == 'live':
                key = selection.identity
                label, provider = descriptor.resolved_label, descriptor.live_scope
                if (type(key) is not ChannelKey or type(label) is not str or not label.strip()
                        or type(provider) is not LiveProviderScope
                        or (selection.expected_build is not None and provider.build != selection.expected_build)
                        or descriptor.mime != LIVE_STREAM_FORMATS[selection.live_format].mime
                        or ((selection.require_source or selection.live_format == 'hls') and not descriptor.source_pinned)
                        or not provider.matches(key, descriptor.source_pinned)):
                    self.cancel()
                    self.state = 'metadata_rejected'
                    return
                if consent is None:
                    if live is not None:
                        live.verified = True
                    self._authorize_live(gui, pending, descriptor, label, provider, live)
                    return
                if (not self._consent_matches(consent, pending) or label != consent.display_label
                        or provider != consent.provider_scope or descriptor.source_pinned != consent.source_pinned):
                    self.cancel()
                    self.state = 'consent_scope_changed'
                    return
            if not self._current(pending) or not self._fresh(descriptor):
                self.cancel()
                self.state = 'cancelled'
                return
            if live is not None:
                live.verified = True
            self.cancel(keep_input=True)
            lease = pending[2][2]
            try:
                factory = self._player_factory
                if factory is None:
                    from .playback_native import NativePlayer
                    factory = NativePlayer
                # A selected past/future programme image is NOT live station art.
                artwork = getattr(w, '_artwork_ui', None) if selection.kind == 'recording' and w.view == 'Recordings' else None
                reference = artwork.ready() if artwork is not None else None
                if reference:
                    descriptor = replace(descriptor, art=(('thumb', reference),))
                self.player = factory(w._dispatcher.assert_owner)
                def admit():
                    return ((consent is None or self._same_inputstream(consent.inputstream_state, live))
                        and self._context_current(selection, pending[2])
                        and self._fresh(descriptor)
                        and (selection.kind != 'live' or (type(consent) is _LiveConsent
                             and consent.binding is self._binding and self._clock() < consent.expires_at))
                        and w._dispatcher.commit_playback(lease))
                windowed = self._preference('playback_start_windowed')
                focus = w._chrome.capture(w._chrome.focus()) if not windowed else None
                mode = {}
                if consent is not None:
                    status, major = consent.inputstream_state
                    if live.addon_id == ADAPTIVE_ID:
                        mode['kodi_major'] = major
                    elif live.addon_id == FFMPEGDIRECT_ID and status == 'enabled':
                        mode['timeshift'] = True
                outcome = self.player.handoff(descriptor, admit=admit, windowed=windowed, **mode)
                if outcome is True and focus is not None and focus.command == 'playback.play':
                    # WindowXML reinitializes after Kodi returns from fullscreen.
                    # Keep only the exact published action, for presentation on return.
                    w._chrome.playback_return = focus
                if outcome is True and selection.kind == 'live':
                    self._live_bookmark = (w._live_session, w._development_config, selection.identity)
                self.state = ('handoff' if outcome is True else
                              'handoff_unknown' if outcome is None else 'handoff_refused')
            except Exception:
                self.state = 'handoff_failed'
                if not w._closed and selection.kind != 'live':
                    gui.Dialog().ok(w.t('playback'), w.t('play_failed'))
            finally:
                w._dispatcher.cancel_playback_input(lease)
            if live is not None:
                live.handoff = _LIVE_HANDOFF.get(self.state)
            if (selection.kind == 'live' and self.state in ('handoff_failed', 'handoff_unknown', 'handoff_refused')
                    and not w._closed and w._owns_playback_foreground()):
                message = (LABEL_PREFIX[live.addon_id] + '_retry_watch' if live.inputstream_changed
                           else 'live_handoff_failed')
                gui.Dialog().ok(w.t('playback'), w.t(message))
            if (self.state == 'handoff' and selection.kind == 'recording'
                    and result.direct_fallback is True):
                try:
                    gui.Dialog().notification(w.t('playback'), w.t('recording_direct_fallback'),
                                              time=4500, sound=False)
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass  # The stream was already handed off exactly once.
        if self.player is not None:
            for state in self.player.poll():
                live = self._live_diagnostic
                if live is not None and live.handoff in ('live_handoff_sent', 'live_handoff_unknown'):
                    if state == 'av_started':
                        live.av_started = True
                    if state in _LIVE_TERMINAL:
                        live.terminal = _LIVE_TERMINAL[state]
                if self._pending is None and self.state != 'handoff_unknown':
                    self.state = state  # callbacks cannot resolve an ambiguous send
                    if state == 'av_started' and self._live_bookmark is not None:
                        session, config, channel = self._live_bookmark
                        self._live_bookmark = None
                        hub = getattr(w, '_hub_session', None)
                        if (hub is not None and w._live_session is session
                                and w._development_config == config
                                and w.get_setting('development_metadata_enabled') is True
                                and w._saved_config() == config):
                            hub.remember_live(channel)

    def _live_failure(self, live):
        w = self.window
        error = live.error
        stage = w.t('live_stage_' + error.stage) if error.stage else w.t('live_stage_preflight')
        reason = w.t(_LIVE_REASONS.get(error.code, 'live_reason_rejected'))
        if error.http_status is not None:
            reason = w.t('live_reason_http_status', status=error.http_status)
        return w.t('live_preflight_failure',
                   phase=w.t('live_phase_recheck' if live.rechecking else 'live_phase_preflight'),
                   stage=stage, reason=reason)

    def diagnostic_text(self):
        self.window._dispatcher.assert_owner()
        live = self._live_diagnostic
        if live is not None and live.session is self.window._live_session:
            w = self.window
            if live.error is not None:
                preflight = self._live_failure(live)
            elif live.verified:
                preflight = w.t('live_verified_after' if live.rechecking else 'live_verified_before')
            elif self._pending is not None:
                preflight = w.t('live_checking_after' if live.rechecking else 'live_checking_before')
            else:
                preflight = w.t('live_check_incomplete')
            diagnostic = w.t('live_diagnostic', preflight=preflight,
                       format=w.t(LIVE_STREAM_FORMATS[live.stream_format].label),
                       handoff=w.t(live.handoff or 'live_handoff_not_attempted'),
                       av=w.t('live_observed' if live.av_started else 'live_not_observed'),
                       terminal=w.t(live.terminal or 'live_not_observed'))
            diagnostic += '\n' + w.t('timeshift_mode_line', mode=w.t(live.mode))
            if live.addon_status is not None:
                prefix = LABEL_PREFIX[live.addon_id] + '_'
                diagnostic += '\n' + w.t(prefix + live.addon_status)
                if live.inputstream_changed:
                    diagnostic += '\n' + w.t(prefix + 'changed')
            return diagnostic
        # An explicit diagnostic checkpoint, not a poll loop or a control gate.
        sample = (self.player.recording_readback() if self.player is not None and self._pending is None
                  else None)
        state = self.state if sample is None else f'{self.state}; {sample.value}'
        if self._error_stage is not None:
            state += ' (' + self._error_stage + ')'
        return text(self.window.strings, 'play_diagnostic', state=state)

    def _detach_player(self):
        player, self.player = self.player, None
        self._live_bookmark = None
        if player is not None:
            player.close()  # detach callbacks only; NEVER stop Kodi

    def close(self):
        self.window._dispatcher.assert_owner()
        self.cancel()
        if self.worker is not None:
            self.worker.close()
            self.worker = None
        self._detach_player()
