"""Owner-only index coordinator. Workers receive frozen DTOs and opaque tokens.

The authoritative repository may advance while the display repository stays
pinned. Action gates are independent of index and metadata admission.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING
from threading import get_ident
from time import monotonic

from .python_compat import dataclass
from . import guide_source_filter
from .guide import GuideController, Selection
from .guide_limits import COMPACT_SLOTS, DAY_SLOTS, DAY_SECONDS, SLOT, refresh_interval
from . import guide_response_ui
from .guide_fixture_data import FixtureMode
from .guide_cache_refresh import IdleGuideCache
from .guide_archive_page import ArchiveSource, adopt_archive
from . import guide_cache_policy
from .guide_index import IndexInput, IndexProduct, matches_input
from .library import LibraryBrowser
from .live_loader import (DevelopmentConfig, FixtureSubmission, IndexedLoadResult,
                          IndexResult, LoadResult, MetadataSubmission,
                          RetirementBundle, SubmissionRejected)
from .live_loader import StatusObservation
from .metadata_http import valid_status_sample
from .live_session import DevelopmentRepository, LiveDataSession
from .models import Event
from .normalization import DataState
from .repository import MockRepository
from .search import SearchRetirement
from .session import OfflineDataSession, Presentation
from .ui_text import text
from .time_display import DEFAULT as DEFAULT_TIME

if TYPE_CHECKING:
    from .kodi_ui import ChannelsWindow


@dataclass(eq=False, slots=True)
class TicketContext:
    window: object
    repository: MockRepository
    controller: GuideController
    session: LiveDataSession | OfflineDataSession
    config: DevelopmentConfig | None
    view: str
    group: str
    revision: int
    receipt: MetadataSubmission | FixtureSubmission | IndexInput
    source: IndexInput | None = None
    applied: bool = False
    preview_requested: bool = False
    preview_accepted: bool = False
    staged_focus: int | None = None
    staged_bookmark: tuple[str, Selection, int, int] | None = None
    right_boundary: int | None = None
    queued_right_from: tuple[str, Selection, int, int] | None = None
    queued_right_pan: tuple[str, Selection, int, int] | None = None
    saved_connect: object = None
    saved_developer: object = None
    archive: ArchiveSource | None = None
    viewport_scroll: bool = False
    rows_refresh: bool = False
    row_filters: tuple | None = None


def display_repository(repository: MockRepository) -> DevelopmentRepository:
    """O(1) DTO reference binding; small group/catalog projection is owner work."""
    result = DevelopmentRepository(repository.now, repository.horizon)
    result.channels, result.events = repository.channels, repository.events
    result.groups = repository.groups
    return result


class GuideRuntime:
    def __init__(self, window: "ChannelsWindow", *, standard_cache=False) -> None:
        self.window = window
        self.standard_cache = standard_cache
        self.cache_resetting = False
        self._cache_invalid = False
        self._validation_draining = False
        self.incarnation = object()
        self.synthetic_owner = object()
        self.context: TicketContext | None = None
        self.result: IndexedLoadResult | IndexResult | None = None
        self.display: IndexedLoadResult | IndexResult | None = None
        self.error: str | None = None
        self.guide_size = None
        self.source_filter: tuple[str, str] | None = None
        self.source_filter_missing = False
        self.revision = 0
        self._needs_prepare = True
        self._fixture: FixtureMode | None = None
        self._cancelled_fixture_ticket: object | None = None
        self._request: tuple[object, DevelopmentConfig, int, int, bool] | None = None
        self._prefer_day = False
        self._last_input = self._next_auto_check = self._next_auto_attempt = self._next_edge_attempt = 0.0
        self._source_epoch = object()
        self._mode: tuple[str, DevelopmentConfig | None] | None = None
        self._attempted: tuple[int, int, int, int | None, tuple[int, int]] | None = None
        self.latest_status: tuple[StatusObservation, TicketContext] | None = None
        loader = getattr(window, '_metadata_loader', None)
        self._disk_cache = IdleGuideCache(guide_sync=getattr(loader, 'guide_sync', None))
        self._disk_profile = None
        self._cache_intent = None
        self._scroll_intent = None
        self._rows_intent = None
        self._scroll_direction = 0
        self._scroll_attempt = None
        self._rows_attempt = None
        self._next_disk_check = 0.0

    def _session(self) -> LiveDataSession | OfflineDataSession:
        return self.window._live_session or self.window.data_session

    def _context(self, receipt: MetadataSubmission | FixtureSubmission | IndexInput) -> TicketContext:
        w = self.window
        context = TicketContext(self.incarnation, w.repository, w.guide, self._session(),
                                w._development_config, w.view, w.guide.group, self.revision, receipt)
        try:
            context.saved_connect = w.get_setting('development_metadata_enabled')
            context.saved_developer = w.get_setting('ShowDeveloperTools')
        except Exception:
            pass
        return context

    def _same_context(self, context: TicketContext, *, allow_preview_route: bool = False) -> bool:
        w = self.window
        return (not w._closed and context.window is self.incarnation
                and self._mode is None and (w._live_session is not None or w.demo_allowed())
                and context.repository is w.repository and context.controller is w.guide
                and context.session is self._session() and context.config is w._development_config
                and context.group == w.guide.group
                and guide_cache_policy.same_view(self, context, allow_preview_route))

    @property
    def cached_display(self):
        return isinstance(self.display, IndexedLoadResult) and self.display.archive is not None

    @property
    def preview_display(self):
        return isinstance(self.display, IndexedLoadResult) and self.display.cold_preview

    def _archive_source(self, config):
        return guide_cache_policy.archive_source(self, config)

    @property
    def ready(self) -> bool:
        w = self.window
        if self.cache_resetting or self._cache_invalid:
            return False
        product = w.guide.current_product
        if self.preview_display:
            return guide_cache_policy.preview_ready(self, product)
        if self.cached_display:
            display = self.display
            return (not w._closed and self._mode is None and self.error is None
                    and w.view == 'Guide' and product is display.index_product
                    and display.archive.channels is w.repository.channels
                    and self._archive_source(getattr(w, '_development_config', None)) is not None
                    and w._recording_ui._current_config() == w._development_config)
        if (w._closed or (w._live_session is None and not w.demo_allowed())
                or self.error is not None or self._fixture is not None or self._mode is not None
                or (self._request is not None and self._request is not self._scroll_intent)
                or not w.guide.prepared_ready
                or product is None or self.result is not None
                or product.events is not w.repository.events
                or product.channels is not w.repository.channels
                or product.source.horizon != w.repository.horizon):
            return False
        if w._live_session is not None:
            return (not w._live_session.loading
                    and w._live_session.accepts_index_origin(product))
        base = w.data_session.guide()
        return (product.source.owner is self.synthetic_owner
                and base.items is product.events and base.updated_at == product.source.fetched_at)

    def presentation(self, base: Presentation[Event]) -> Presentation[Event]:
        return guide_response_ui.presentation(self, base)

    def selected(self, event: Event | None = None) -> Event | None:
        w = self.window
        if self.cached_display or self.preview_display:
            return None  # Browse-only pages carry no live action or Search proof.
        if (w.view not in ("Guide", "Search") or w._development_blocked is not None or not self.ready):
            return None
        base = w._live_session.guide() if w._live_session is not None else w.data_session.guide()
        if not base.can_browse or base.loading:
            return None
        if w._live_session is not None:
            # Exact current logical configuration, including post-modal changes.
            if (w.get_setting("development_metadata_enabled") is not True
                    or w._saved_config() != w._development_config):
                return None
        selected = event if event is not None else w.guide.selected_event()
        product = w.guide.current_product
        if selected is None or product is None or w.guide.channel(selected.channel) is None:
            return None
        schedule = product.schedules.get(selected.channel)
        if schedule is None:
            return None
        index = schedule.positions.get((selected.id, selected.start))
        return selected if index is not None and schedule.events[index] is selected else None

    def invalidate_view(self) -> None:
        self._scroll_direction = 0
        self._scroll_attempt = None
        self._rows_attempt = None
        self.latest_status = None
        # Installed all-T indices remain valid for O(C) local collection changes.
        # A pending old-view preparation is cancelled without cancelling HTTP.
        self.revision += 1
        if self.context is not None and not self._same_context(self.context, allow_preview_route=True):
            self.window._metadata_loader.cancel_index(self.context.receipt.ticket)
        self._needs_prepare = True

    def request(self, anchor: int, *, focus: int | None = None, background: bool = False,
                prefer_cache: bool = False, scroll: bool = False, rows_refresh: bool = False) -> None:
        if self.cache_resetting:
            return
        mode = self._mode
        config = self.window._development_config if mode is None else mode[1] if mode[0] == 'live' else None
        if config is None:
            return
        self.latest_status = None  # at intent admission, including deferred submissions
        self._request = (self._source_epoch, config, max(0, anchor),
                         max(0, anchor if focus is None else focus), background)
        self._cache_intent = self._request if prefer_cache else None
        self._scroll_intent = self._request if scroll else None
        self._rows_intent = self._request if rows_refresh else None
        if not scroll and not rows_refresh:
            self._scroll_direction = 0
        self.error = None
        self._needs_prepare = False
        self._start_request()

    def reenter(self, anchor: int) -> bool:
        w = self.window
        loader = w._metadata_loader
        if (self.cache_resetting or self._cache_invalid or w._live_session is None or not loader.work_quiet
                or self.result is not None or self.context is not None
                or loader.retirement_busy or self._request is not None):
            return False
        # prepare() additionally rejects any published-unconsumed load. Public
        # drain ordering is maintained by process_pending before this route.
        if not w._live_session.reenter(anchor):
            return False
        w._intended_anchor = anchor
        self._needs_prepare = True
        self.error = None
        self._attempted = None
        self.prepare()
        return True

    def _hold_caches(self, result=None) -> object | None:
        w = self.window
        return w._metadata_loader.offer_retirement(RetirementBundle(
            result=result, events=w.repository.events,
            cached_events=(w._live_session.cached_event_refs() if w._live_session
                           else (w.data_session._events,)), search=self._search_hold(),
            resources=w._live_session.cached_resource_refs() if w._live_session else ()))

    def _search_hold(self) -> SearchRetirement:
        w = self.window
        return SearchRetirement(w._search_snapshot,
            w._search_index.retirement_records if w._search_index is not None else ())

    def _start_request(self) -> None:
        w = self.window
        request = self._request
        if request is None or self.result is not None or self._mode is not None:
            return
        session, config = w._live_session, w._development_config
        epoch, requested_config, anchor, focus, background = request
        if (background or w.view == 'Guide') and w._playback_ui.live_pending:
            return
        if (epoch is not self._source_epoch or session is None or config is None
                or config != requested_config or w._development_blocked is not None
                or w._recording_ui._current_config() != config):
            self._request = None
            return
        rows_refresh = request is self._rows_intent
        if not rows_refresh:
            self._disk_cache.cancel()
            if self._disk_cache.busy:
                return  # Let any in-flight Guide body finish before starting another.
        token = self._hold_caches()
        if token is None:
            return
        cold = session._generation is None
        if cold:
            # Keep the first useful Guide small regardless of preload policy.
            anchor = focus = w.utc_now()
        start = anchor - anchor % SLOT
        slots = DAY_SLOTS if self._prefer_day and not cold and not self.standard_cache else COMPACT_SLOTS
        ticket = object()
        archive = self._archive_source(config) if request is self._cache_intent and not cold else None
        if archive is not None:
            archive = replace(archive, viewport_keys=guide_cache_policy.viewport_keys(w.guide))
        if request is self._cache_intent and self.standard_cache and archive is None:
            self._request = None
            w._metadata_loader.commit_retirement(token)
            return
        options = {'archive': archive} if archive is not None else {}
        if not background:
            options.update(guide_cache_policy.preview_options(self, session, slots))
        if self.standard_cache:
            try:
                options['cache_profile'] = w._recording_ui._programme_profile()
            except (AttributeError, RuntimeError, ValueError):
                options['cache_profile'] = ''
        generation = w._metadata_loader.request(config, start, guide_windows=slots, index_owner=session.incarnation,
            index_ticket=ticket, guide_preset=guide_response_ui.current_preset(w), **options)
        receipt = w._metadata_loader.submitted(generation)
        self.context = self._context(receipt) if receipt is not None else None
        if self.context is not None:
            self.context.preview_requested = options.get('allow_cold_preview', False)
        if background and self.context is not None:
            self.context.staged_focus = focus
            self.context.staged_bookmark = w.guide.bookmark()
            self.context.archive = archive
            self.context.viewport_scroll = request is self._scroll_intent
            self.context.rows_refresh = rows_refresh
            if archive is not None and (archive.viewport_keys is not None or rows_refresh):
                self.context.row_filters = w.guide.source_filter, w.guide.channel_preferences
            previous_start, previous_end = w.guide.repository.horizon
            if ((previous_end - previous_start == DAY_SECONDS
                 and start == previous_end - guide_cache_policy.RIGHT_OVERLAP
                 or archive is not None and 0 < previous_end-start <= 3*3600)
                    and start <= focus < previous_end):
                self.context.right_boundary = previous_end
        else:
            session.begin(generation, start, guide_windows=slots, index_ticket=ticket)
            w._intended_anchor = focus
            w._clear_search_cache()
        self._request = None
        w._metadata_loader.commit_retirement(token)

    def refresh_cached_selection(self):
        """Refresh a browse-only page without replaying Select."""
        if not (self.cached_display or self.preview_display) or not self.ready:
            return False
        guide = self.window.guide
        anchor = guide.selection.anchor
        if self.preview_display:
            self.request(guide.repository.horizon[0], focus=anchor)
        else:
            self.request(anchor, focus=anchor, background=True)
        return True

    def at_now_edge(self) -> bool:
        w = self.window
        if w._live_session is None:
            return False
        now = w.utc_now()
        return w.guide.viewport <= now - now % SLOT and w.guide.selection.anchor <= now

    def scroll_slot(self, direction: int) -> bool | None:
        """Move the visible time first; coverage is acquired independently."""
        bounds = guide_cache_policy.time_range(self)
        if bounds is None:
            return None
        guide = self.window.guide
        viewport = guide.viewport
        moved = guide.shift_slot(direction, *bounds)
        if moved and guide.viewport != viewport:
            self._scroll_direction = direction
            guide_cache_policy.cover_scroll(self)
        return moved

    extend_right = guide_cache_policy.extend_right

    def _pan_at_edge(self) -> None:
        """Extend a clipped programme without crossing to the next airing."""
        w = self.window
        context = self.context
        if context is not None:
            if context.staged_focus is not None and context.queued_right_pan is None:
                # One repeat-proof gesture, revoked by any changed bookmark.
                context.queued_right_pan = w.guide.bookmark()
                context.queued_right_from = None
            return
        # Compact coverage or an unavailable preload: use a single bounded,
        # overlapping worker request starting at the next visible tick.
        tick = monotonic()
        if self._request is None and w._metadata_loader.work_quiet and tick >= self._next_edge_attempt:
            self._next_edge_attempt = tick + 15
            viewport = w.guide.viewport + SLOT
            focus = max(viewport, w.guide.selection.anchor)
            if self.standard_cache:
                guide_cache_policy.request_page(self,viewport,focus)
            else:
                self.request(viewport,focus=focus,background=True)

    def cross_edge(self, left: bool) -> None:
        w = self.window
        if self.preview_display or (self.standard_cache and self._request is not None):
            return
        start, end = w.guide.repository.horizon if self.standard_cache else w.repository.horizon
        if not left:
            if self.window.guide.continues_right():
                self._pan_at_edge()
                return
            # The preload already covers this next time; do not restart it on
            # rapid Right repeats. Moving forward works after its bounded swap.
            context = self.context
            if context is None or context.staged_focus is None:
                if self.standard_cache:
                    guide_cache_policy.request_page(self,end,end)
                else:
                    w._request_live(end)
            elif context.right_boundary == end and context.queued_right_from is None:
                # One explicit crossing is enough. Never replay held repeats
                # after publishing, and don't jump if the user changed course.
                context.queued_right_from = self.window.guide.bookmark()
        else:
            now = self.window.utc_now()
            current_window = now - now % SLOT
            if start > current_window:
                if self.standard_cache:
                    guide_cache_policy.request_page(self,max(current_window,start-(end-start)),max(now,start-SLOT))
                else:
                    self.request(max(current_window, start - (end - start)), focus=max(now, start - SLOT))

    def note_input(self) -> None:
        self._last_input = monotonic()
        self._disk_cache.cancel()

    def automatic_refresh(self) -> None:
        """Refresh from the active Hub only."""
        guide_cache_policy.warm(self,monotonic())
        tick = monotonic()
        if tick < self._next_auto_check:
            return
        self._next_auto_check = tick + 5
        w = self.window
        if (w._live_session is None or not self.ready or self.preview_display or w._playback_ui.live_pending
                or tick < self._next_auto_attempt
                or w.view not in ('Dashboard', 'Guide', 'Search', 'Settings')
                or self.context is not None or not w._metadata_loader.work_quiet
                or w._route.parent is not None or not w._owns_input()
                or (w.view == 'Guide' and w._chrome.guide_region != 'grid')):
            return
        if self.cached_display:
            guide_cache_policy.refresh_now_gap(self, tick)
            return
        interval = refresh_interval(w.get_setting('guide_refresh_hours'))
        product = w.guide.current_product
        now = w.utc_now()
        start, end = product.source.horizon
        warming = not self.standard_cache and self._prefer_day and end - start < DAY_SECONDS
        if not warming and (not interval or now - product.source.fetched_at < interval
                            or tick - self._last_input < 3):
            return
        # Back off if a due refresh cannot replace the accepted snapshot.
        self._next_auto_attempt = tick + 900
        selection = w.guide.selection.anchor
        # Day rollover opens at Now unless there's a newer visible selection.
        focus = selection if now <= selection < now + DAY_SECONDS else now
        self.request(start if warming else now, focus=focus, background=True)

    def fixture(self, mode: FixtureMode) -> None:
        self.latest_status = None
        if (self.window._live_session is not None or self.window._closed
                or not self.window.demo_allowed()):
            return
        self.revision += 1
        self.error = None
        self._fixture = mode
        self._needs_prepare = False
        if self.result is None:
            # No borrowed publication exists. The worker still owns invalidated
            # in-flight/pending/unborrowed sources; don't leave an obsolete scalar
            # receipt preventing the latest fixed fixture from being submitted.
            self.context = None
        self.window._metadata_loader.cancel()
        self._start_fixture()

    def cancel_fixture(self) -> bool:
        """Back cancels a pending fixed fixture, preserving the accepted display."""
        if self._fixture is None:
            return False
        self._fixture = None
        self._needs_prepare = False
        self.revision += 1
        if self.context is not None:
            self._cancelled_fixture_ticket = self.context.receipt.ticket
        if self.result is None:
            self.context = None
        self.error = None
        self.window._metadata_loader.cancel()
        return True

    def _start_fixture(self) -> None:
        if self._fixture is None or self.result is not None or not self.window.demo_allowed():
            return
        w = self.window
        receipt = w._metadata_loader.fixture(self._fixture, 1_800_000_000,
                                             self.revision, self.synthetic_owner, object())
        if isinstance(receipt, SubmissionRejected):
            return
        self.context = self._context(receipt)
        # Keep _fixture until accepted: metadata ready is not fixture/index ready.

    def prepare(self) -> None:
        w = self.window
        if (self._mode is not None or w._development_blocked is not None
                or (w._live_session is None and not w.demo_allowed())):
            self._needs_prepare = False
            return
        base = w._live_session.guide() if w._live_session else w.data_session.guide()
        key = (id(self._session()), id(base.items), id(w.repository.channels),
               base.updated_at, w.repository.horizon)
        if key != self._attempted and not self.ready:
            self._needs_prepare = True
        if (not self._needs_prepare or self.context is not None or self.result is not None
                or self._fixture is not None or self._request is not None or self.error):
            return
        session = w._live_session
        if session is not None:
            base = session.guide()
            origin = session.guide_origin
            if session.loading or origin is None:
                return
            source = w._metadata_loader.prepare(origin.events, origin.channels, origin.namespace,
                origin.version, origin.horizon, origin.fetched_at, origin.owner, origin.ticket,
                origin.metadata_generation, delivery=origin.delivery, group_numbers=True, native_roster=True)
        else:
            base = w.data_session.guide()
            if base.updated_at is None or base.loading:
                return
            w.repository.events = base.items
            source = w._metadata_loader.prepare(base.items, w.repository.channels, "synthetic",
                "fixture", w.repository.horizon, base.updated_at, self.synthetic_owner, object())
        if isinstance(source, SubmissionRejected):
            return
        self.context = self._context(source)
        self.context.source = source
        self._attempted = key
        self._needs_prepare = False

    def cancel_cache_work(self):
        self.cache_resetting = True
        self.latest_status = None
        self._request = self._cache_intent = self._scroll_intent = self._rows_intent = None
        self._fixture = None
        self.context = None
        self._needs_prepare = False
        self._disk_cache.cancel()
        self.window._metadata_loader.cancel()

    def clear_cache_memory(self):
        """Release the Guide display and session windows without switching the DVR."""
        w = self.window
        loader = w._metadata_loader
        if loader.busy or self._disk_cache.busy or loader.retirement_busy:
            return False
        if self.result is not None:
            token = loader.offer_retirement(RetirementBundle(result=self.result))
            if token is not None:
                self.result = None
                loader.commit_retirement(token)
            return False
        if w._live_session is not None:
            token = loader.offer_retirement(RetirementBundle(
                result=self.display, product=w.guide.current_product, events=w.repository.events,
                cached_events=w._live_session.cached_event_refs(), search=self._search_hold()))
            if token is None:
                return False
            w._live_session.clear_guide()
            w.guide = GuideController(display_repository(w.repository), deferred=True, strings=w.strings,
                                      channel_order=w.guide.channel_order)
            self.display = None
            w._render_memo.reset()
            w._clear_search_cache()
            w._guide_return = w._search_return = None
            w._intended_anchor = None
            loader.commit_retirement(token)
        self._disk_cache = IdleGuideCache(guide_sync=loader.guide_sync)
        loader.guide_sync.clear()
        self.guide_size = None
        self._next_auto_check = self._next_auto_attempt = self._next_edge_attempt = self._next_disk_check = 0.0
        self._rows_attempt = self._scroll_attempt = self._attempted = None
        self._scroll_direction = 0
        self.revision += 1
        self._needs_prepare = False
        w._paint_pending = True
        return True

    def poll(self) -> bool:
        """Drain/apply metadata BEFORE arbitration for pure cache preparation."""
        w = self.window
        changed = False
        if self.cache_resetting:
            if not self._validation_draining or not self.clear_cache_memory():
                return False
            self.cache_resetting = self._validation_draining = False
            self.error = 'cache_validation_failed'
            return True
        if self.result is None:
            result = w._metadata_loader.poll()
            if isinstance(result, (IndexedLoadResult, IndexResult)):
                self.result = result
            elif isinstance(result, LoadResult):
                self.latest_status = None
                # Runtime always submits tokened loads; never bless an untokened
                # result supplied by an old caller/test double.
                # Untokened/fixture results cannot establish an actual build.
            result = None
        if self.result is not None:
            changed = self._consume() or changed
        if self.cache_resetting:
            return changed
        # A native view can change through several menu/helper paths. Detect it
        # here as well as explicit collection callbacks; never cancel current HTTP.
        if self.context is not None and not self._same_context(self.context, allow_preview_route=True):
            w._metadata_loader.cancel_index(self.context.receipt.ticket)
        if self._mode is not None:
            changed = self._change_mode() or changed
        elif self._request is not None:
            self._start_request()
        elif self._fixture is not None:
            if self.context is None:
                self._start_fixture()
        else:
            self.prepare()
        guide_cache_policy.cover_scroll(self)
        guide_cache_policy.cover_rows(self)
        return changed

    _staged_anchor = guide_cache_policy.staged_anchor

    def _consume(self) -> bool:
        w = self.window
        result, context = self.result, self.context
        if result is None:
            return False
        if isinstance(result, IndexedLoadResult) and result.index_error == 'cache_validation_failed':
            if context is not None and w._metadata_loader.owns_result(result, context.receipt):
                self.cancel_cache_work()
                self._cache_invalid = self._validation_draining = True
                return True
        # Watch keeps its Guide selection until handoff or cancellation.
        if context is not None and w.view == 'Guide' and w._playback_ui.live_pending:
            return False
        if isinstance(result, IndexedLoadResult) and result.archive is not None:
            return adopt_archive(self, result, context)
        if isinstance(result, IndexedLoadResult) and context is not None and not context.applied:
            staged = context.staged_focus is not None
            snapshot = result.snapshot
            incomplete_day = (result.guide_windows == DAY_SLOTS and snapshot is not None
                              and snapshot.channels.state in (DataState.READY, DataState.EMPTY)
                              and snapshot.events.state not in (DataState.READY, DataState.EMPTY))
            current_stage = (staged and self._same_context(context)
                             and w._metadata_loader.owns_result(result, context.receipt))
            staged_anchor = (self._staged_anchor(context, snapshot.horizon)
                             if current_stage and not incomplete_day and snapshot is not None
                             and result.index_product is not None
                             and snapshot.events.state in (DataState.READY, DataState.EMPTY) else None)
            discard_stage = staged and staged_anchor is None
            token = self._hold_caches(result if discard_stage or incomplete_day else None)
            if token is None:
                return False
            if discard_stage:
                if current_stage and result.guide_size is not None:
                    self.guide_size = result.guide_size
                if current_stage and incomplete_day:
                    # The next explicit edge movement uses a compact read.
                    # Keep the active Guide instead of replacing it with failed
                    # coverage or repeatedly trying an oversized day window.
                    self._prefer_day = False
                    self._next_edge_attempt = 0.0
                    bookmark = w.guide.bookmark()
                    if context.queued_right_from == bookmark and context.right_boundary is not None:
                        boundary = context.right_boundary
                        self._request = (self._source_epoch, context.config, boundary, boundary, True)
                    elif context.queued_right_pan == bookmark:
                        viewport = w.guide.viewport + SLOT
                        focus = max(viewport, w.guide.selection.anchor)
                        self._request = (self._source_epoch, context.config, viewport, focus, True)
                self.result = self.context = None
                del result, context, snapshot
                w._metadata_loader.commit_retirement(token)
                return current_stage and self.guide_size is not None
            if (w._live_session is context.session
                    and context.config is w._development_config
                    and context.window is self.incarnation
                    and isinstance(context.receipt, MetadataSubmission)
                    and context.receipt.owner is w._live_session.incarnation
                    and w._saved_config() == context.config
                    and w.get_setting('development_metadata_enabled') is True
                    and w._metadata_loader.owns_result(result, context.receipt)):
                if staged:
                    w._intended_anchor = staged_anchor
                    w._live_session.begin(result.generation, result.requested_start,
                                          result.guide_windows, index_ticket=context.receipt.ticket)
                if incomplete_day:
                    # A large or incompatible provider range must not strand
                    # an installation. Fall back to its original 30-min reads.
                    self._prefer_day = False
                    focus = w._intended_anchor
                    self.result = self.context = None
                    self._request = (self._source_epoch, context.config, result.requested_start,
                                     result.requested_start if focus is None else focus, False)
                    del result, context, snapshot
                    w._metadata_loader.commit_retirement(token)
                    return False
                accepted = w._live_session.apply(result)
                context.preview_accepted = accepted and result.cold_preview
                if accepted:
                    self.guide_size = result.guide_size
                if accepted and result.snapshot is not None:
                    guide_source_filter.apply_catalog(self, result.snapshot)
                self.latest_status = None
                observation = result.status_observation
                if (accepted and type(observation) is StatusObservation
                        and isinstance(context.receipt, MetadataSubmission)
                        and self._same_context(context)
                        and w._metadata_loader.owns_result(result, context.receipt)
                        and observation.receipt is context.receipt
                        and valid_status_sample(observation.sample)
                        and observation.config == context.config
                        and observation.requested_start == result.requested_start
                        and observation.guide_windows == result.guide_windows
                        and context.receipt.metadata_generation == result.generation
                        and context.receipt.work_generation == result.work_generation
                        and context.receipt.owner is w._live_session.incarnation
                        and context.saved_connect is True
                        and w.get_setting('development_metadata_enabled') is context.saved_connect
                        and w.get_setting('ShowDeveloperTools') is context.saved_developer
                        and w._saved_config() == context.config):
                    self.latest_status = (observation, context)
                w.library.update(w.repository.recordings)
            context.applied = True
            w._clear_search_cache()
            w._metadata_loader.commit_retirement(token)
            return True  # retirement must drain before display swap
        product, source = result.index_product, result.index_source
        if context is not None and source is not None and product is not None:
            valid = (self._same_context(context, allow_preview_route=True)
                     and w._metadata_loader.owns_result(result, context.receipt)
                     and product.source is source and matches_input(product, source)
                     and (context.source is None or context.source is source))
            if valid and isinstance(result, IndexedLoadResult) and result.cold_preview:
                if guide_cache_policy.accepts_preview(self, context, source):
                    return self._adopt(result, product, source)
                valid = False
            elif valid and w._live_session is not None:
                valid = w._live_session.accepts_index_origin(product)
            elif valid and isinstance(context.receipt, FixtureSubmission):
                fixture = result.fixture if isinstance(result, IndexResult) else None
                valid = (fixture is not None and source.owner is self.synthetic_owner
                         and source.ticket is context.receipt.ticket
                         and fixture.channels is source.channels and fixture.events is source.events
                         and fixture.horizon == source.horizon and fixture.fetched_at == source.fetched_at
                         and fixture.mode is context.receipt.mode and fixture.revision == context.receipt.revision
                         and fixture.now == context.receipt.now)
            elif valid:
                base = w.data_session.guide()
                valid = (base.items is source.events and base.updated_at == source.fetched_at
                         and source.channels is w.repository.channels and source.owner is self.synthetic_owner
                         and source.horizon == w.repository.horizon and not base.loading)
            if valid and not (isinstance(result, IndexResult) and result.fixture is not None):
                valid = (source.events is w.repository.events and source.channels is w.repository.channels
                         and source.horizon == w.repository.horizon)
            if valid:
                return self._adopt(result, product, source)
        # Missing inputs use the same borrowed-result retirement path below.
        token = w._metadata_loader.offer_retirement(RetirementBundle(result=result))
        if token is None:
            return False
        # Do not resubmit an error forever. View-only cancellation permits ONE
        # latest preparation after unchanged metadata has been applied normally.
        self.error = result.index_error or "index_unavailable"
        retry = self.error == "index_cancelled" or (context is not None and not self._same_context(context))
        cancelled_fixture = (isinstance(result, IndexResult)
            and isinstance(result.receipt, FixtureSubmission)
            and result.receipt.ticket is self._cancelled_fixture_ticket)
        if cancelled_fixture:
            retry = False
            self.error = None
        self.result = self.context = None
        self._needs_prepare = retry
        if not retry:
            self._fixture = None
        if retry:
            self.error = None
        del result, context, source, product
        w._metadata_loader.commit_retirement(token)
        return True

    def _adopt(self, result: IndexedLoadResult | IndexResult, product: IndexProduct,
               source: IndexInput) -> bool:
        w = self.window
        fixture = result.fixture if isinstance(result, IndexResult) else None
        cold_preview = isinstance(result, IndexedLoadResult) and result.cold_preview
        if fixture is not None:
            repository = DevelopmentRepository(fixture.now, fixture.horizon)
            repository.channels, repository.events = fixture.channels, fixture.events
            repository.groups = fixture.groups
        else:
            repository = display_repository(w.repository)
            if cold_preview or (isinstance(result, IndexedLoadResult) and result.archive is not None):
                repository.channels, repository.events, repository.horizon = source.channels, source.events, source.horizon
                repository.now = max(source.horizon[0], min(repository.now, source.horizon[1]-1))
        live = w._live_session
        controller = GuideController(display_repository(repository), deferred=True,
            projection=live.channel_projection if live and not cold_preview else None, strings=w.strings,
            channel_order=w.guide.channel_order, group_numbers=source.group_numbers)
        if w._live_session is not None:
            from .channel_preferences_ui import read
            controller.apply_channel_preferences(read(w, w._development_config, repository.channels), refresh=False)
            controller.set_source_filter(self.source_filter, refresh=False)
        controller.group = w.guide.group if w.guide.group in controller.groups else "All"
        controller.selection, controller.viewport, controller.top = (
            w.guide.selection, w.guide.viewport, w.guide.top)
        if w._intended_anchor is not None:
            controller.selection = replace(controller.selection, anchor=w._intended_anchor)
        if not controller.adopt_prepared(product, source, fallback=w.guide):
            self.error = "index_unavailable"
            return False
        if self.context is not None and (self.context.viewport_scroll or self.context.rows_refresh):
            controller.timeline_limit = w.guide.timeline_limit
            controller.restore_slot(w.guide.viewport, w.guide.selection.anchor, keep=True)
        if (self.context is not None and self.context.queued_right_pan == w.guide.bookmark()
                and controller.selection == w.guide.selection and controller.viewport == w.guide.viewport):
            controller.pan_right_continuation()
        if fixture is None and w._live_session is None and not source.events:
            # Preserve the synthetic scenario bookmark independently of the
            # accepted empty index; selected() still rejects an empty schedule.
            controller.selection = w.guide.selection
        token = w._metadata_loader.replace_display(result, RetirementBundle(
            result=self.display, product=w.guide.current_product, events=w.repository.events,
            cached_events=(w._live_session.cached_event_refs() if w._live_session
                           else (w.data_session._events,)), search=self._search_hold(),
            resources=w._live_session.cached_resource_refs() if w._live_session else ()))
        if token is None:
            return False
        # Relinquish OLD identity-bound owner holders under the uncommitted
        # worker hold. The next render is too late: drain may follow commit
        # immediately. SDK controls stay owner-only; these caches are bounded.
        w._render_memo.reset()
        w._clear_search_cache()
        if fixture is not None:
            w.repository = repository
            w._guide_return = None
            w.data_session = OfflineDataSession(repository, fixture.mode.value, strings=w.strings)
            w._large_fixture = fixture.mode in (FixtureMode.LARGE500, FixtureMode.DENSE500_48H)
            w.stress_fixture = False
            w.library = LibraryBrowser((), strings=w.strings,
                                       stamp=getattr(w, "time_display", DEFAULT_TIME).stamp)
            w._reset_search()
            w._reset_dvr()
        w.guide = controller
        if self.context is not None:
            if self.context.right_boundary is not None and not self.context.rows_refresh:
                self._next_edge_attempt = 0.0   # Success: allow the next advance immediately.
            # _consume's local context must not keep the old controller/maps
            # alive beyond commit and later destroy them on the owner thread.
            self.context.controller = controller
            self.context.repository = w.repository
            self.context.session = self._session()
        self.display = result
        self._cache_invalid = False
        self.result = self.context = None
        self._fixture = None
        self.error = None
        if isinstance(result, IndexedLoadResult):
            self.guide_size = None
        self._needs_prepare = False
        w._intended_anchor = None
        w._metadata_loader.commit_retirement(token)
        return True

    def mode(self, kind: str, config: DevelopmentConfig | None = None) -> None:
        self.latest_status = None
        self._cache_invalid = False
        if kind not in ('live', 'no_connection', 'normal', 'stress'):
            raise ValueError('Unknown fixed guide mode')
        if kind in ('normal', 'stress') and not (self.window.transient_demo_mode is True
                and self.window.developer_enabled() and not self.window._closed):
            return
        series = getattr(self.window, '_series_ui', None)
        if series is not None:
            series.close()  # Revoke before the old session can be held for retirement.
        if kind in ('live', 'no_connection'):
            self.window.transient_demo_mode = False
        self._source_epoch = object()
        self.guide_size = None
        self._disk_cache.cancel()
        self.source_filter = None
        self.source_filter_missing = False
        self._request = None
        self.window._intended_anchor = None
        self._mode = (kind, config)
        self._prefer_day = kind == "live"
        self._next_auto_check = self._next_auto_attempt = self._next_edge_attempt = 0.0
        self._scroll_direction = 0
        self._scroll_attempt = None
        # Invalidate only scalar return intent at the switch boundary. Large
        # search/index references still follow the worker retirement handoff.
        self.window._guide_return = None
        self.window._search_return = None
        self.window._dvr_return = None
        # Paint admission changes even when the swap finishes synchronously or
        # awaits retirement. Existing controller/repository/display pins stay
        # until _change_mode obtains its worker hold; painting does not detach.
        self.window._paint_pending = True
        self.window._metadata_loader.cancel()
        self.revision += 1
        self._change_mode()

    def _change_mode(self) -> bool:
        if self._mode is None or self.result is not None:
            return False
        w = self.window
        token = w._metadata_loader.offer_retirement(RetirementBundle(
            result=self.display, product=w.guide.current_product, events=w.repository.events,
            cached_events=(w._live_session.cached_event_refs() if w._live_session
                           else (w.data_session._events,)), search=self._search_hold(),
            resources=w._live_session.cached_resource_refs() if w._live_session else ()))
        if token is None:
            return False
        w._render_memo.reset()
        kind, config = self._mode
        w._recording_ui.close()
        if w._live_session is not None:
            w._live_session.detach_event_refs()
        if kind == "live":
            w._live_session = LiveDataSession(config.namespace if config else "channels-dvr-development",
                config.expected_version if config else "2026.08.07.0346", strings=w.strings)
            w.repository = w._live_session.repository
            w.data_session = OfflineDataSession(DevelopmentRepository(0, (0, 7200)), strings=w.strings)
        elif kind == 'no_connection':
            w._live_session = None
            w.repository = DevelopmentRepository(0, (0, 7200))
            w.data_session = OfflineDataSession(w.repository, strings=w.strings)
        else:
            w._live_session = None
            # Only the bounded legacy normal/stress seed is generated on owner.
            # Preserve existing recordings/jobs/airings; ALL index CPU is worker.
            if kind == "stress":
                from .guide_fixtures import stress_repository
                w.repository = stress_repository()
            else:
                w.repository = MockRepository()
            w.data_session = OfflineDataSession(w.repository, kind, strings=w.strings)
        w._development_config = config
        w.guide = GuideController(display_repository(w.repository), deferred=True, strings=w.strings,
                                  channel_order=w.guide.channel_order)
        self.display = None
        w.library = LibraryBrowser(w.repository.recordings, strings=w.strings,
                                   stamp=getattr(w, "time_display", DEFAULT_TIME).stamp)
        w.positions.clear()
        w._guide_return = None
        w._reset_dvr()
        w._reset_search()
        w.stress_fixture = kind == "stress"
        w._large_fixture = False
        w._intended_anchor = None
        self.synthetic_owner = object()
        self.context = None
        self._fixture = None
        self._mode = None
        self.error = None
        self._attempted = None
        self._needs_prepare = kind in ('normal', 'stress') and w.demo_allowed()
        w._metadata_loader.commit_retirement(token)
        return True

    def close(self) -> None:
        self._disk_cache.cancel()
        self.latest_status = None
        w = self.window
        # Final attachment works even while an ordinary retirement is draining.
        # No owner poll is needed after GUI close; commit precedes super.close().
        token = w._metadata_loader.offer_final_close(RetirementBundle(
            result=self.result or self.display, product=w.guide.current_product,
            events=w.repository.events,
            cached_events=(w._live_session.cached_event_refs() if w._live_session
                            else (w.data_session._events,)), search=self._search_hold(),
            resources=w._live_session.cached_resource_refs() if w._live_session else ()))
        w._render_memo.reset()
        if w._live_session is not None:
            w._live_session.detach_event_refs()
        w._reset_search()
        w.guide.detach_product()
        w.guide.repository.events = ()
        w.repository.events = ()
        w.data_session = OfflineDataSession(DevelopmentRepository(0, (0, 7200)), strings=w.strings)
        self.result = self.display = self.context = None
        w._metadata_loader.commit_final_close(token)

    def diagnostic(self) -> str:
        product = self.window.guide.current_product
        return text(self.window.strings, 'diagnostic_index', owner=get_ident(),
            worker=self.window._metadata_loader.worker_ident, ready=self.ready, deferred=self.window.guide.deferred,
            channels=len(product.channels) if product else 0, events=len(product.events) if product else 0,
            pending=self.context is not None, error=self.error or 'none')
