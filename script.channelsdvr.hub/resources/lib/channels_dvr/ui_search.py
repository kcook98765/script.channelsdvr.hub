"""Owner-only Search adapter; recordings also support an explicit local index."""

from __future__ import annotations

from itertools import islice

from .browser import Row, recording_key, recording_row, scheduled_row
from .dvr_ui import PassRows
from .time_display import DEFAULT as DEFAULT_TIME
from .guide_projection import ChannelProjection
from .models import Job, Recording
from .normalization import DataState
from .pass_browser import display_text
from .search import MAX_SEARCH_CHANNELS, ProgrammeSearchIndex, airing_key, normalize_query
from .search_projection import (MAX_LISTING_RECORDS, GuideScope, GuideSnapshot, Listing,
                                ListingCoverage, PassEntry, PassId, ProgrammeId, RecordingId,
                                ScheduledId, SearchCategory, SearchHit, project_search)
from .session import Presentation
from .sync_status import enabled
from .ui_recording_index import RecordingIndexUI
from .ui_menu import command, group_label, select
from .ui_modal import dialog_for, modal_input
from .ui_routes import ScheduledReveal, SearchReturn, enter, route_fence


CATEGORIES = dict(zip(SearchCategory, ('recordings_all', 'search_category_guide', 'recordings',
                                      'search_category_scheduled', 'dvr_passes')))
TAB_COMMANDS = {'search.tab.' + category.value: category for category in CATEGORIES}
TABS = dict(zip(range(220, 225), TAB_COMMANDS))
LABELS = {**{code: CATEGORIES[category] for code, category in TAB_COMMANDS.items()},
    'search.tab.scheduled': 'scheduled',  # Full category name remains in heading and Coverage.
    'search.programmes': 'search_programmes', 'search.context': 'search', 'search.query': 'search',
    'search.record_index_refresh': 'record_index_refresh',
    'search.clear': 'search_clear', 'search.reveal': 'show_in_guide', 'search.coverage': 'search_coverage',
}


def _health(data, *, partial=False, capped=False, loading=False, unavailable=False):
    if data is None:
        return ListingCoverage(loading=loading, unavailable=unavailable)
    return ListingCoverage(loading=loading or data.loading, stale=data.stale and data.updated_at is not None,
                           partial=partial or data.state == DataState.PARTIAL,
                           unavailable=unavailable or data.state in (DataState.OUTAGE, DataState.MALFORMED,
                                                                     DataState.UNSUPPORTED), capped=capped)


def _signature(data):
    # No large tuple is pinned in an activation or projection cache key.
    return None if data is None else (id(data.items), data.updated_at, data.loading, data.stale, data.state)


class SearchUI:
    def __init__(self, window):
        self.w = window
        self.category = SearchCategory.ALL
        self._source = None
        self._serial = 0
        self._scheduled_current: bool | None = None
        self._selection_scope: tuple | None = None
        self._guide_anchor: ProgrammeId | None = None
        self.record_index = RecordingIndexUI(window)
        self.invalidate()

    def invalidate(self):
        self._key = None
        self._page = None
        self._hits: tuple[SearchHit, ...] = ()
        self._rows: tuple[Row, ...] = ()
        self._empty = {}
        self._shown_record_index = None
        self.publication = object()

    def close(self):
        self.record_index.close()

    def reset(self):
        self.close()
        self.category = SearchCategory.ALL
        self._source = None
        self._guide_anchor = self._selection_scope = None
        self.invalidate()

    def set_category(self, category):
        if self.category is not category:
            self.category = category
            self._guide_anchor = None
            self.w.search_selection = None
            self.w.positions['Search'] = 0
            self.invalidate()

    def active_tab(self):
        return next(ident for ident, code in TABS.items() if TAB_COMMANDS[code] is self.category)

    def _admission(self):
        w = self.w
        runtime, live = w._guide_runtime, w._live_session
        if (w._closed or w._development_blocked is not None or runtime._mode is not None
                or getattr(live, '_version_blocked', False)):
            return None
        if live is not None:
            return live if w._recording_ui._current_config() is not None else None
        return w.data_session if w.demo_allowed() else None

    def _inputs(self):
        w = self.w
        admitted = self._admission()
        live = w._live_session
        binding = ((live.incarnation, getattr(live, 'actual_version', None)) if live is not None else
                   (id(w.data_session), w._guide_runtime.synthetic_owner))
        if binding != self._source:
            self._source = binding
            self._serial += 1
            w.search_selection = None
            w.positions['Search'] = 0
            self._guide_anchor = None
            self.invalidate()
        if admitted is None:
            return admitted, (None,) * 4
        return admitted, (admitted.guide(), admitted.recordings(), admitted.jobs(), w._dvr.search_data())

    def _guide(self, data):
        w = self.w
        runtime, live = w._guide_runtime, w._live_session
        product = w.guide.current_product
        error = runtime.error is not None
        coherent = (data.updated_at is not None and data.items is w.repository.events
                    and w.guide.repository.horizon == w.repository.horizon
                    and ((product is not None and product.events is data.items
                          and product.channels is w.repository.channels
                          and w.guide.prepared_ready and (live is None or live.accepts_index_origin(product)))
                         or (live is None and not w.guide.deferred)))
        warnings = getattr(live, 'snapshot_warning_codes', ())
        gap = w.guide.projection.footer if coherent else ''
        coverage = _health(data, loading=not coherent and not error and data.updated_at is not None
                           and (data.state in (None, DataState.READY, DataState.EMPTY)),
                           unavailable=error, partial=bool(gap) or any(code in warnings for code in
                               ('guide_station_missing', 'guide_station_unqualified')),
                           capped=coherent and len(w.guide.provider_channels) > MAX_SEARCH_CHANNELS)
        if not coherent:
            return Listing(coverage=coverage)
        events, channels = data.items, w.repository.channels
        if w._search_index is None or w._search_snapshot is not events or w._search_channels is not channels:
            prepared = product.search_index if product is not None else None
            w._search_index = prepared if prepared is not None else ProgrammeSearchIndex(events, channels)
            w._search_snapshot, w._search_channels = events, channels
        scope = GuideScope(w.repository.horizon,
                           tuple(c.key for c in islice(w.guide.provider_channels, MAX_SEARCH_CHANNELS)))
        return Listing(GuideSnapshot(w._search_index, scope), coverage)

    def page(self):
        w = self.w
        admitted, data = self._inputs()
        guide, recordings, jobs, passes = data
        live = w._live_session
        product = w.guide.current_product
        warnings = getattr(live, 'snapshot_warning_codes', ())
        index_result = self.record_index.active()
        key = (normalize_query(w.search_query), self.category, admitted is not None, self._serial,
               getattr(live, '_generation', None), getattr(live, '_catalog_epoch', None),
               getattr(w.data_session, '_revision', None), w._guide_runtime.revision,
               w._guide_runtime.error, w._guide_runtime._mode is not None,
               w.guide.group, w.repository.horizon, id(w.guide.provider_channels),
               product.source.ticket if product is not None else None, id(w.library.search_records),
               tuple(warnings), tuple(_signature(item) for item in data), id(index_result),
               self.record_index.requested(), self.record_index.failed)
        if self._page is not None and key == self._key:
            return self._page
        pending = w._guide_runtime._mode
        loading = pending is not None and pending[0] == 'live' and pending[1] is not None
        missing = ListingCoverage(loading=loading, unavailable=not loading)
        listing_guide: Listing[GuideSnapshot] = Listing(coverage=missing)
        listing_recordings: Listing[tuple[Recording, ...]] = Listing(coverage=missing)
        listing_jobs: Listing[tuple[Job, ...]] = Listing(coverage=missing)
        listing_passes: Listing[tuple[PassEntry, ...]] = Listing(coverage=missing)
        if admitted is not None:
            listing_guide = self._guide(guide)
            # Demo snapshots can change without visiting the Recordings route.
            # The live browser has already admitted/validated the same leaf batch.
            records = self._records(recordings)
            listing_recordings = Listing(records if recordings.updated_at is not None else None,
                _health(recordings, partial=(live is not None and w.library.coverage_limited)
                        or 'offset_scan_not_snapshot_consistent' in warnings,
                        capped=bool({'files_page_limit', 'files_time_limit'}.intersection(warnings)),
                        loading=records is None and recordings.updated_at is not None))
            if index_result is not None and (index_result.indexed or index_result.complete):
                listing_recordings = Listing(index_result.items, ListingCoverage(
                    loading=index_result.building, stale=index_result.stale,
                    partial=not index_result.complete,
                    unavailable=index_result.status in ('changed', 'unavailable'),
                    capped=index_result.limited))
            else:
                index_result = None
            listing_jobs = Listing(jobs.items if jobs.updated_at is not None else None, _health(jobs))
            entries = (tuple(PassEntry(row.key, row.name) for row in islice(passes.items, MAX_LISTING_RECORDS))
                       if passes.updated_at is not None else None)
            listing_passes = Listing(entries, _health(passes, capped=len(passes.items) > MAX_LISTING_RECORDS,
                                                       partial=bool(entries and any(not item.name for item in entries))))
        page = project_search(w.search_query, source=str(self._serial), category=self.category,
                              guide=listing_guide, recordings=listing_recordings,
                              scheduled=listing_jobs, passes=listing_passes)
        snapshots: dict[SearchCategory, GuideSnapshot | tuple[Recording | Job | PassEntry, ...] | None] = {
            SearchCategory.GUIDE: listing_guide.snapshot,
            SearchCategory.RECORDINGS: listing_recordings.snapshot,
            SearchCategory.SCHEDULED: listing_jobs.snapshot,
            SearchCategory.PASSES: listing_passes.snapshot,
        }
        empty = {}
        rows, hits = [], []
        for group in page.groups:
            snapshot = snapshots[group.category]
            index_category = index_result is not None and group.category is SearchCategory.RECORDINGS
            empty[group.category] = ((index_result.complete and index_result.indexed == 0) if index_category else
                snapshot == () or (isinstance(snapshot, GuideSnapshot)
                and not group.hits and not group.coverage.capped and not snapshot.index.coverage_partial
                and not snapshot.index.has_programmes(snapshot.scope.channels, snapshot.scope.horizon)))
            for hit in group.hits:
                hits.append(hit)
                title = display_text(hit.title, 100, w.strings) or w.t('unknown')
                if isinstance(hit.id, ProgrammeId):
                    channel = w.guide.channel(hit.id.channel)
                    if channel is not None:
                        title += ' | ' + (display_text(f'{channel.number} {channel.name}', 50, w.strings) or '')
                        if len(w.guide.members(channel.key)) > 1:
                            source = display_text(w.guide.projection.source_label(channel.key), 50, w.strings)
                            if source:
                                title += ' | ' + source
                if hit.when is not None:
                    try:
                        title += ' | ' + getattr(w, 'time_display', DEFAULT_TIME).stamp(hit.when)
                    except (ValueError, OverflowError, OSError):
                        pass
                rows.append(Row(repr(hit.id), f"{w.t(CATEGORIES[group.category])}: {title}", ''))
        selection_scope = self._serial, page.query, self.category, w.repository.horizon, w.guide.group
        match = w.search_selection
        if admitted is None or selection_scope != self._selection_scope:
            self._guide_anchor = None
        elif listing_guide.snapshot is None and listing_guide.coverage.loading:
            # Keep only an ID through the metadata/index publication gap. The
            # painted fallback remains operable and explicit movement wins.
            if isinstance(match, ProgrammeId):
                self._guide_anchor = match
        else:
            if self._guide_anchor is not None and page.find(self._guide_anchor) is not None:
                match = self._guide_anchor
            self._guide_anchor = None
        self._selection_scope = selection_scope
        pos = min(w.positions.get('Search', 0), max(0, len(hits)-1))
        pos = next((i for i, hit in enumerate(hits) if hit.id == match), pos)
        w.positions['Search'] = pos
        if self.record_index.requested():
            # Async publications do not select a different row. The position
            # is only a visual cursor; OK or directional navigation selects.
            w.search_selection = match if any(hit.id == match for hit in hits) else None
        else:
            w.search_selection = hits[pos].id if hits else None
        self._shown_record_index = index_result
        self._page, self._key, self._rows, self._hits = page, key, tuple(rows), tuple(hits)
        self._empty = empty
        self.publication = object()
        if w.view == 'Search':
            w._paint_pending = True  # Revalidation may discover change before the idle status tick.
        return page

    def tick(self):
        if self.record_index.poll():
            self.invalidate()
        return self.page()

    def rows(self):
        self.page()
        return self._rows

    def _records(self, data):
        if self.w._live_session is None or not data.items:
            return data.items
        return self.w.library.search_records_for(data.items)

    def index_can_select(self):
        self.page()
        return self.record_index.requested() and bool(self._hits)

    def indexed_recording(self):
        self.page()
        identity = self.w.search_selection
        result = self._shown_record_index
        if result is None or not isinstance(identity, RecordingId):
            return None
        if self._page.find(identity) is None:
            return None
        key = identity.namespace, identity.provenance, identity.recording_id
        matches = [row for row in result.items if recording_key(row) == key]
        return (matches[0], result) if len(matches) == 1 else None

    def _scheduled_observation(self, admitted, data):
        w, live = self.w, self.w._live_session
        if live is not None and live._generation is None:
            return None
        health = _health(data)
        if not data.can_browse or data.updated_at is None or health.stale or health.loading or health.unavailable:
            return None
        source = ((live.incarnation, w._development_config, live._generation, live.actual_version)
                  if live is not None else (id(admitted), w._guide_runtime.synthetic_owner))
        return source, _signature(data)

    def scheduled_child_data(self) -> Presentation[Job]:
        """Revalidate the exact reveal receipt before painting or opening any row."""
        w = self.w
        link = w._search_return.scheduled if w._search_return is not None else None
        admitted = self._admission() if link is not None else None
        data = admitted.jobs() if admitted is not None else None
        current = (link is not None and data is not None
                   and self._scheduled_observation(admitted, data) == link.observation
                   and any(job is link.job for job in islice(data.items, MAX_LISTING_RECORDS)))
        if current != self._scheduled_current:
            self._scheduled_current = current
            w._paint_pending = True
        if current and data is not None:
            return data
        return Presentation((), DataState.OUTAGE, False, False, None, None,
                            w.t('unavailable'), w.t('search_select_result'), False)

    def select(self, position):
        self.page()
        if self._hits:
            self._guide_anchor = None
            self.w.search_selection = self._hits[position].id

    def hit_key(self, position):
        return self._hits[position].id

    def select_hit(self, identity):
        self.page()
        for index, hit in enumerate(self._hits):
            if hit.id == identity:
                self._guide_anchor = None
                self.w.positions['Search'] = index
                self.w.search_selection = hit.id
                self.w._paint_pending = True
                return True
        return False

    def _scope_label(self, page):
        w = self.w
        if page.guide_scope is None:
            return ''
        start, end = page.guide_scope.horizon
        group = group_label(w.strings, w.guide.group) + f' ({len(page.guide_scope.channels)})'
        return w.t('guide_range', group=group, start=getattr(w, 'time_display', DEFAULT_TIME).stamp(start), end=getattr(w, 'time_display', DEFAULT_TIME).stamp(end))

    def _coverage(self, page, *, compact=False):
        w = self.w
        for group in page.groups:
            c = group.coverage
            states = [key for flag, key in ((not group.has_snapshot and not (compact and c.unavailable), 'cache_none'),
                      (c.loading and (self._shown_record_index is None or enabled(w)), 'live_loading'), (c.stale, 'dashboard_stale'),
                      (c.partial, 'search_partial'), (c.unavailable, 'unavailable'),
                      (c.capped, 'search_capped'), (group.truncated, 'truncated')) if flag]
            if group.has_snapshot:
                states.insert(0, 'live_empty' if self._empty[group.category] else
                              'search_no_matches' if page.query and not group.hits and group.coverage_complete
                              and not group.truncated else 'cache_fresh')
            label = {SearchCategory.GUIDE: 'guide', SearchCategory.SCHEDULED: 'scheduled'}.get(
                group.category, CATEGORIES[group.category]) if compact else CATEGORIES[group.category]
            yield f"{w.t(label)}: {', '.join(w.t(key).strip() for key in states)}"

    def paint_status(self):
        page = self.page()
        self.w._label(114, self.record_index.status()
                      or '  •  '.join(self._coverage(page, compact=True)))

    def render(self):
        w, page = self.w, self.page()
        selected = w._render_rows(self._rows)
        query = display_text(page.query, 80, w.strings)
        category = w.t(CATEGORIES[self.category])
        w._label(112, w.t('search_heading', query=query, group=category) if query else category)
        w._label(116, self._scope_label(page))
        if self._rows:
            status = 'search_rows_status'
        elif not page.query:
            status = 'search_query_prompt'
        elif all(g.coverage_complete and not g.truncated for g in page.groups):
            status = 'live_empty' if all(self._empty.values()) else 'search_no_matches'
        else:
            status = 'search_coverage'
        w._label(113, w.t(status, position=selected + 1, count=len(self._rows)))
        scope = ('record_index_local' if self._shown_record_index is not None else
                 'record_index_page' if self.record_index.requested() else 'search_local')
        w._label(115, w.t(scope) + (' | ' + w.t('demo_footer') if w.demo_allowed() else ''))
        self.paint_status()

    def _target(self, *, complete=False):
        w, page = self.w, self.page()
        if self._shown_record_index is not None:
            indexed = self.indexed_recording()
            return w.search_selection if indexed is not None and not complete else None
        for group in page.groups:
            health = group.coverage
            if (not group.has_snapshot or health.loading or health.stale or health.unavailable
                    or (complete and not group.coverage_complete)):
                continue
            for hit in group.hits:
                if hit.id == w.search_selection:
                    return hit.id
        return None

    def _entity(self, identity):
        """Re-read exact accepted identities, never bind by row index, title or label."""
        w = self.w
        if identity is None or identity != self._target():
            return None
        admitted = self._admission()
        if admitted is None:
            return None
        if isinstance(identity, ProgrammeId):
            product = w.guide.current_product
            airing_lookup = identity.channel, identity.event_id, identity.start
            if product is not None:
                schedule = product.schedules.get(identity.channel)
                index = schedule.positions.get(airing_lookup[1:]) if schedule is not None else None
                event = schedule.events[index] if schedule is not None and index is not None else None
            else:
                records = w._search_index.retirement_records if w._search_index is not None else ()
                event = next((event for event, _ in records if airing_key(event) == airing_lookup), None)
            return w.selected_indexed_event(event) if event is not None else None
        if isinstance(identity, RecordingId):
            if self._shown_record_index is not None:
                indexed = self.indexed_recording()
                return indexed[0] if indexed is not None else None
            records = self._records(admitted.recordings()) or ()
            recording_lookup = identity.namespace, identity.provenance, identity.recording_id
            return next((r for r in islice(records, MAX_LISTING_RECORDS) if recording_key(r) == recording_lookup), None)
        if isinstance(identity, ScheduledId):
            return next((j for j in islice(admitted.jobs().items, MAX_LISTING_RECORDS) if j.id == identity.job_id), None)
        return next((r for r in islice(w._dvr.search_data().items, MAX_LISTING_RECORDS) if r.key == identity.pass_id), None)

    def event(self):
        # Playback (also after the consent modal) needs complete local input;
        # the typed detail/reveal path independently permits disclosed partial data.
        identity = self._target(complete=True)
        event = self._entity(identity) if isinstance(identity, ProgrammeId) else None
        return event if self.w.guide.event_action_allowed(event, watch=True) else None

    def actionable(self):
        identity = self._target()
        return identity is not None and (not isinstance(identity, ProgrammeId) or self.w._guide_runtime.ready)

    def open_label(self):
        return 'search_open_recording' if isinstance(self.w.search_selection, RecordingId) else 'details'

    def reveal_label(self):
        identity = self._target()
        if isinstance(identity, ProgrammeId) and self.w._guide_runtime.ready:
            return 'show_in_guide'
        if isinstance(identity, (ScheduledId, PassId)):
            return 'search_show_dvr'
        return None

    def reveal(self, gui, origin, *, expected=None):
        w = self.w
        identity = self._target()
        entity = self._entity(identity) if expected is None or expected == identity else None
        if entity is None:
            dialog_for(w, gui).ok(w.t('search_result'), w.t('search_select_result'))
            return
        position = w.positions.get('Search', 0)
        bookmark = SearchReturn(identity, self.category, w.search_query, position, origin)
        with modal_input(w):
            if isinstance(identity, ProgrammeId):
                guide = w.guide.bookmark()
                if w.guide.focus_event(entity, reveal_source=True):
                    enter(w, 'Guide', guide_return=guide, search_return=bookmark)
            elif isinstance(identity, (ScheduledId, PassId)):
                dvr = w._dvr.bookmark()
                if isinstance(identity, PassId):
                    items = w._dvr.search_data().items
                    if not w._dvr.hit(items, identity.pass_id):
                        return
                    w._dvr.tab = 'dvr.passes'
                else:
                    admitted = self._admission()
                    if admitted is None:
                        return
                    data = admitted.jobs()
                    observation = self._scheduled_observation(admitted, data)
                    if observation is None:
                        return
                    items = data.items
                    index = next((i for i, job in enumerate(items) if job is entity), None)
                    if index is None:
                        return
                    bookmark = SearchReturn(identity, self.category, w.search_query, position, origin,
                                            ScheduledReveal(items[index], observation))
                    w._dvr.tab = 'dvr.scheduled'
                    w._dvr_selected, w.positions['DVR'] = identity.job_id, index
                enter(w, 'DVR', dvr_return=dvr, search_return=bookmark)

    def details(self, gui, allow_reveal, origin):
        w = self.w
        if self.w.search_selection is None and self.index_can_select():
            self.select(self.w.positions.get('Search', 0))
        identity = self._target()
        entity = self._entity(identity)
        dialog = dialog_for(w, gui)
        if entity is None:
            dialog.ok(w.t('search_result'), w.t('search_select_result'))
            return
        if allow_reveal and self.reveal_label() is not None:
            intent = w._chrome.command_activation('selection.open', 'details')
            choice = select(dialog, w.strings, 'search_result',
                            (('details', 'details'), ('reveal', self.reveal_label())))
            if choice is None or not w._owns_input() or not w._chrome.command_current(intent):
                return
            if self._entity(identity) is not entity:
                return
            if choice == 'reveal':
                self.reveal(gui, origin, expected=identity)
                return
        if isinstance(identity, ProgrammeId):
            w._show_event_details(entity)
            return
        if isinstance(identity, RecordingId):
            row = recording_row(entity, w.strings, stamp=getattr(w, 'time_display', DEFAULT_TIME).stamp)
        elif isinstance(identity, PassId):
            row = PassRows((entity,), w.strings)[0]
        else:
            projection = ChannelProjection(w.strings).update(w.repository.channels)
            row = scheduled_row(entity, w.repository.events, projection, w.strings, demo=w.demo_allowed(), stamp=getattr(w, 'time_display', DEFAULT_TIME).stamp)
        dialog.textviewer(row.label, row.detail)

    def execute(self, gui, code, origin):
        w = self.w
        if code in ('search.programmes', 'search.context'):
            category = (SearchCategory.GUIDE if w.view == 'Guide' else
                        SearchCategory.RECORDINGS if w.view == 'Recordings' else
                        SearchCategory.PASSES if w._dvr.passes else SearchCategory.SCHEDULED)
            enter(w, 'Search', search_context=(category, origin))
            return
        if code == 'search.reveal':
            self.reveal(gui, origin)
            return
        if code == 'search.record_index_refresh':
            with modal_input(w):
                if self.record_index.request(refresh=True):
                    w.search_selection = None
                    self.invalidate()
                    route_fence(w, guide=False)
                    w.render()
                    w._chrome.initialize_focus(origin)
            return
        if code == 'search.coverage':
            page = self.page()
            index_status = self.record_index.status()
            scope = ('record_index_local' if self._shown_record_index is not None else
                     'record_index_page' if index_status else 'search_local')
            dialog_for(w, gui).textviewer(w.t('search_coverage'), '\n'.join(filter(None,
                (w.t(scope), index_status, self._scope_label(page), *self._coverage(page)))))
            return
        if code in TAB_COMMANDS:
            category = TAB_COMMANDS[code]
            if category is not self.category:
                with modal_input(w):
                    self.set_category(category)
                    self.record_index.request()
                    route_fence(w, guide=False)
                    w.render()
                    w._chrome.initialize_focus(origin)
            return
        submission = ('', None) if code == 'search.clear' else self._query(gui)
        if submission is None:
            return
        value, receipt = submission
        try:
            normalize_query(value)
        except ValueError:
            dialog_for(w, gui).ok(w.t('search'), w.t('search_limit'))
            return
        with modal_input(w):
            w._set_search_query(value)
            if self.record_index.request():
                w.search_selection = None
                self.invalidate()
            if receipt is not None:
                w._hub_session.remember_search_term(receipt, value)
            route_fence(w, guide=False)
            w.render()
            # A successful explicit search should hand the remote to the results;
            # with no actionable result, keep it on Search instead of Coverage.
            preferred = (100 if self.actionable() and not self.record_index.requested() else 306)
            w._chrome.initialize_focus(preferred)

    def _query(self, gui):
        w = self.w
        intent = w._chrome.command_activation('search.query', 'search')
        dialog = dialog_for(w, gui)
        source, terms = w._hub_session.recent_search()
        presets = ('special', 'atlas', 'sample', 'no-match-xyz') if w.demo_allowed() else ()
        entries = [('enter', w.t('search_enter')), ('clear', w.t('search_clear'))]
        entries.extend((f'preset.{i}', w.t('demo_preset', query=preset)) for i, preset in enumerate(presets))
        recent = {f'recent.{i}': term for i, term in enumerate(terms)}
        for code, term in recent.items():
            if (label := display_text(term, 72, w.strings)) is not None:
                entries.append((code, f"{w.t('recordings_recent')}: {label}"))
        if len(entries) == 2 and not normalize_query(w.search_query):
            chosen = 'enter'  # No useful choice before the first search.
        else:
            chosen = command(tuple(entries), dialog.select(w.t('search'), [label for _, label in entries]))
        if chosen is None or not w._owns_input() or not w._chrome.command_current(intent):
            return None
        if chosen == 'clear':
            return '', None
        if chosen.startswith('preset.'):
            return (presets[int(chosen[len('preset.'):])], None) if w.demo_allowed() else None
        recalled = recent.get(chosen)
        if source is not None:
            current, available = w._hub_session.recent_search()
            if source != current or (recalled is not None and recalled not in available):
                return None
        # Selecting a recent term prefills input only. Search still requires
        # an explicit nonempty submission from the normal input dialog.
        value = dialog.input(w.t('search_input'), defaultt=recalled if recalled is not None else w.search_query,
                             type=gui.INPUT_ALPHANUM)
        if not value or not w._owns_input() or not w._chrome.command_current(intent):
            return None
        if source is not None and w._hub_session.recent_search()[0] != source:
            return None
        return value, source
