from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, PropertyMock, patch

from channels_dvr.guide import GuideController
from channels_dvr.guide_index import IndexInput, build_index
from channels_dvr.guide_limits import DAY_BATCH, DAY_SECONDS, DAY_SLOTS, refresh_interval
from channels_dvr.guide_runtime import GuideRuntime
from channels_dvr.live_session import DevelopmentRepository
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_repository import load_metadata
from channels_dvr.normalization import DataState
from test_metadata_repository import FakeClient, NOW, guide


class DailyGuideTests(unittest.TestCase):
    def result(self):
        c = FakeClient()
        c.windows = [[guide(start=NOW + i * DAY_BATCH, duration=DAY_BATCH,
                            title='Evening feature' if i == 3 else 'Programme')]
                     for i in range(4)]
        return c, load_metadata(c, time_s=NOW, guide_windows=DAY_SLOTS)

    def test_four_bounded_reads_provide_the_day_and_advance_focus_locally(self):
        client, result = self.result()
        self.assertEqual([('guide', NOW + i * DAY_BATCH, DAY_BATCH) for i in range(4)],
                         [req for req in client.calls if req[0] == 'guide'])
        self.assertEqual((NOW, NOW + DAY_SECONDS), result.horizon)
        repo = DevelopmentRepository(NOW, result.horizon)
        repo.channels, repo.events = result.channels.items, result.events.items
        source = IndexInput(repo.events, repo.channels, result.namespace, result.version,
                            result.horizon, NOW, 1, object(), object(), 1)
        product = build_index(source)
        self.assertEqual('Evening feature', product.search_index.search('Evening feature').matches[0].title)
        controller = GuideController(repo, deferred=True)
        self.assertTrue(controller.adopt_prepared(product, source))
        before = tuple(client.calls)
        for step in range(27):
            previous = controller.viewport
            controller.horizontal(1)
            if step < 8:
                self.assertEqual(controller.viewport, previous + 1800)
        self.assertEqual('Evening feature', controller.selected_event().title)
        self.assertEqual(tuple(client.calls), before)

    def test_partial_download_is_not_a_complete_day(self):
        client = FakeClient()
        client.windows = [[guide()], MetadataError('response_too_large')]
        partial = load_metadata(client, time_s=NOW, guide_windows=DAY_SLOTS)
        self.assertIs(partial.events.state, DataState.PARTIAL)
        self.assertEqual(1, dict(partial.events.counts)['completed_windows'])

    def test_bounded_event_index_is_never_presented_as_a_full_day(self):
        client = FakeClient()
        client.windows = [[guide(), guide(start=NOW + 60)], [], [], []]
        with patch('channels_dvr.metadata_repository.DAY_EVENT_LIMIT', 1):
            capped = load_metadata(client, time_s=NOW, guide_windows=DAY_SLOTS)
        self.assertIs(capped.events.state, DataState.PARTIAL)
        self.assertEqual(len(capped.events.items), 1)
        self.assertIn('guide_day_limit', capped.events.warnings)

    def test_large_lineup_scroll_anchors_compact_fetch_at_visible_viewport(self):
        from channels_dvr.guide_cache_policy import cover_scroll
        viewport, end = NOW + 3600, NOW + 5400
        guide_view = NS(repository=NS(horizon=(NOW, end)), viewport=viewport, span=7200,
                        selection=NS(anchor=viewport))
        window = NS(view='Guide', guide=guide_view, repository=NS(channels=(None,)*7744),
                    _metadata_loader=NS(work_quiet=True), _chrome=NS(guide_region='grid'),
                    _owns_input=lambda: True, _playback_ui=NS(live_pending=False))
        for direction in (1, -1):
            runtime = NS(window=window, _scroll_direction=direction, context=None, _request=None,
                         result=None, ready=True, _scroll_attempt=None)
            with patch('channels_dvr.guide_cache_policy.time_range', return_value=(NOW,NOW+DAY_SECONDS)), \
                    patch('channels_dvr.guide_cache_policy.request_page') as request:
                cover_scroll(runtime)
                request.assert_called_once_with(runtime,viewport,viewport,scroll=True)

    def test_stationary_dense_scroll_never_reloads_a_fully_covered_viewport(self):
        from channels_dvr.guide_cache_policy import cover_scroll
        viewport = NOW + 3600
        g = NS(repository=NS(horizon=(viewport, viewport+7200)), viewport=viewport,
               span=7200, selection=NS(anchor=viewport))
        w = NS(view='Guide', guide=g, repository=NS(channels=(None,)*7744),
               _metadata_loader=NS(work_quiet=True), _chrome=NS(guide_region='grid'),
               _owns_input=lambda: True, _playback_ui=NS(live_pending=False))
        runtime = NS(window=w, _scroll_direction=1, context=None, _request=None,
                     result=None, ready=True, _scroll_attempt=None)
        with patch('channels_dvr.guide_cache_policy.time_range', return_value=(NOW, NOW+DAY_SECONDS)), \
                patch('channels_dvr.guide_cache_policy.request_page') as request, \
                patch('channels_dvr.guide_cache_policy.monotonic', side_effect=range(0, 12, 2)):
            for _ in range(6):
                cover_scroll(runtime)
            request.assert_not_called()
        # Ordinary wide-page behavior is unmodified.
        w.repository.channels = (None,)*500
        with patch('channels_dvr.guide_cache_policy.time_range', return_value=(NOW, NOW+DAY_SECONDS)), \
                patch('channels_dvr.guide_cache_policy.request_page') as request:
            cover_scroll(runtime)
            request.assert_called_once_with(runtime, viewport-3600, viewport, scroll=True)

    def test_scroll_result_only_adds_visible_coverage_or_preserves_sparse_prefetch(self):
        from channels_dvr.guide_cache_policy import scroll_relevant
        vp = NOW+3600
        guide = NS(viewport=vp, span=7200, timeline_limit=None,
                   repository=NS(horizon=(NOW, NOW + 9000)))
        self.assertFalse(scroll_relevant(guide, (NOW, vp+3600), dense=True))
        self.assertFalse(scroll_relevant(guide, (NOW, vp+3600), dense=False))
        self.assertFalse(scroll_relevant(guide, (NOW, NOW+9000), dense=True))
        self.assertTrue(scroll_relevant(guide, (NOW, NOW+9000), dense=False))
        self.assertTrue(scroll_relevant(guide, (vp, vp+7200), dense=True))
        self.assertFalse(scroll_relevant(guide, (vp+1800, vp+9000), dense=True))
        guide.timeline_limit = vp+1200
        self.assertFalse(scroll_relevant(guide, (vp, vp+7200), dense=True))

    def test_daily_default_refresh_waits_for_idle_and_preserves_future_focus(self):
        window = NS(_live_session=object(), view='Guide', _metadata_loader=NS(work_quiet=True),
                    _route=NS(parent=None), _chrome=NS(guide_region='grid'),
                    _owns_input=lambda: True, get_setting=lambda _: '', _playback_ui=NS(live_pending=False),
                    utc_now=Mock(return_value=NOW+DAY_SECONDS-1),
                    guide=NS(current_product=NS(source=NS(fetched_at=NOW, horizon=(NOW, NOW+DAY_SECONDS))),
                             selection=NS(anchor=NOW+DAY_SECONDS+1200)))
        runtime=GuideRuntime(window)
        runtime._prefer_day=True
        runtime.request=Mock()
        with patch.object(GuideRuntime, 'ready', new_callable=PropertyMock, return_value=True):
            with patch('channels_dvr.guide_runtime.monotonic',return_value=100):
                runtime.automatic_refresh()
            runtime.request.assert_not_called()
            window.utc_now.return_value += 1
            with patch('channels_dvr.guide_runtime.monotonic',return_value=107):
                runtime.note_input()
                runtime.automatic_refresh()
            runtime.request.assert_not_called()
            with patch('channels_dvr.guide_runtime.monotonic',return_value=113):
                runtime.automatic_refresh()
            runtime.request.assert_called_once_with(NOW+DAY_SECONDS, focus=NOW+DAY_SECONDS+1200,
                                                   background=True)
            with patch('channels_dvr.guide_runtime.monotonic',return_value=119):
                runtime.automatic_refresh()
            self.assertEqual(runtime.request.call_count,1)

    def test_cached_empty_now_slot_refreshes_live_once_when_idle(self):
        window = NS(_live_session=object(), view='Guide', _metadata_loader=NS(work_quiet=True),
                    _route=NS(parent=None), _chrome=NS(guide_region='grid'),
                    _owns_input=lambda: True, get_setting=Mock(return_value='0'), _playback_ui=NS(live_pending=False),
                    utc_now=lambda: NOW+60,
                    guide=NS(viewport=NOW, selection=NS(anchor=NOW),
                             selected_event=Mock(return_value=None)))
        runtime = GuideRuntime(window)
        runtime.request = Mock()
        with patch.object(GuideRuntime, 'ready', new_callable=PropertyMock, return_value=True), \
             patch.object(GuideRuntime, 'cached_display', new_callable=PropertyMock, return_value=True), \
             patch('channels_dvr.guide_runtime.monotonic', return_value=100) as tick:
            runtime.automatic_refresh()  # Automatic refresh disabled.
            window.get_setting.return_value = ''
            tick.return_value = 105
            window.guide.selection.anchor = NOW + 1800
            runtime.automatic_refresh()  # Future listing should stay on disk.
            tick.return_value = 110
            window.guide.selection.anchor = NOW
            window.guide.selected_event.return_value = object()
            runtime.automatic_refresh()  # Current slot already has a listing.
            tick.return_value = 115
            runtime.note_input()
            window.guide.selected_event.return_value = None
            runtime.automatic_refresh()  # Still navigating.
            runtime.request.assert_not_called()
            tick.return_value = 120
            runtime.automatic_refresh()
            tick.return_value = 125
            runtime.automatic_refresh()
            runtime.request.assert_called_once_with(NOW, focus=NOW, background=True)

    def test_warming_is_independent_of_the_due_refresh_setting(self):
        window = NS(_live_session=object(), view='Guide', _metadata_loader=NS(work_quiet=True),
                    _route=NS(parent=None), _chrome=NS(guide_region='grid'),
                    _owns_input=lambda: True, get_setting=lambda _: '0', _playback_ui=NS(live_pending=False),
                    utc_now=lambda: NOW+60,
                    guide=NS(current_product=NS(source=NS(fetched_at=NOW,
                                                         horizon=(NOW,NOW+7200))),
                             selection=NS(anchor=NOW+3600)))
        runtime = GuideRuntime(window)
        runtime._prefer_day = True
        runtime.request = Mock()
        with patch.object(GuideRuntime, 'ready', new_callable=PropertyMock, return_value=True):
            with patch('channels_dvr.guide_runtime.monotonic',return_value=100):
                runtime.note_input()
                runtime.automatic_refresh()
        runtime.request.assert_called_once_with(NOW,focus=NOW+3600,background=True)

    def test_right_preload_overlaps_the_visible_grid_before_the_edge(self):
        w = NS(_metadata_loader=NS(work_quiet=True),
               guide=NS(repository=NS(horizon=(NOW,NOW+DAY_SECONDS)),
                        selection=NS(anchor=NOW+18*3600-1)))
        runtime = GuideRuntime(w)
        runtime._prefer_day = True
        runtime.request = Mock()
        with patch.object(GuideRuntime,'ready',new_callable=PropertyMock,return_value=True):
            runtime.extend_right()
            runtime.request.assert_not_called()
            w.guide.selection.anchor += 1
            runtime.extend_right()
            runtime.request.assert_called_once_with(NOW+16*3600,focus=NOW+18*3600,background=True)

    def test_repeated_right_at_pending_edge_records_at_most_one_advance(self):
        w=NS(repository=NS(horizon=(NOW,NOW+DAY_SECONDS)),_request_live=Mock(),
             guide=NS(selection=NS(anchor=NOW+DAY_SECONDS-1), continues_right=lambda: False,
                      bookmark=lambda: ('same cursor',)))
        runtime=GuideRuntime(w)
        runtime.context=NS(staged_focus=NOW+18*3600,right_boundary=NOW+DAY_SECONDS,queued_right_from=None)
        for _ in range(8):
            runtime.cross_edge(False)
        self.assertEqual(runtime.context.queued_right_from, ('same cursor',))
        w._request_live.assert_not_called()

    def test_continuation_edge_only_queues_one_exact_bookmark(self):
        w = NS(repository=NS(horizon=(NOW, NOW+DAY_SECONDS)), _request_live=Mock(),
               guide=NS(continues_right=lambda: True, bookmark=lambda: ('bookmark',)))
        runtime = GuideRuntime(w)
        context = NS(staged_focus=NOW, right_boundary=NOW+DAY_SECONDS, queued_right_pan=None)
        runtime.context = context
        for _ in range(8):
            runtime.cross_edge(False)
        self.assertEqual(context.queued_right_pan, ('bookmark',))
        w._request_live.assert_not_called()

    def test_compact_continuation_uses_bounded_overlapping_worker(self):
        w = NS(repository=NS(horizon=(NOW, NOW+7200)), _request_live=Mock(),
               guide=NS(continues_right=lambda: True, viewport=NOW, selection=NS(anchor=NOW+1800)),
               _metadata_loader=NS(work_quiet=True))
        runtime = GuideRuntime(w)
        runtime.request = Mock()
        with patch('channels_dvr.guide_runtime.monotonic', return_value=100):
            for _ in range(8):
                runtime.cross_edge(False)
        runtime.request.assert_called_once_with(NOW+1800, focus=NOW+1800, background=True)
        w._request_live.assert_not_called()

    def staged(self, *, incomplete=False):
        from channels_dvr.guide_index import IndexInput
        from channels_dvr.live_loader import IndexedLoadResult, MetadataSubmission
        from channels_dvr.models import Channel, ChannelKey
        config = object()
        session = NS(incarnation=object(), begin=Mock(), apply=Mock(return_value=False))
        repo = DevelopmentRepository(NOW, (NOW, NOW + DAY_SECONDS))
        repo.channels = (Channel(ChannelKey('synthetic', 'source-a', '001'), '07.1', 'First'),)
        ctrl = GuideController(repo)
        w = NS(_closed=False, _live_session=session, _development_config=config, view='Guide',
               _playback_ui=NS(live_pending=False),
               guide=ctrl, repository=repo, _intended_anchor=None, _saved_config=lambda: config,
               get_setting=lambda _: True,
               _metadata_loader=NS(owns_result=lambda *_: True, commit_retirement=Mock()),
               _clear_search_cache=Mock(), library=NS(update=Mock()))
        rt = GuideRuntime(w)
        rt._prefer_day = True
        receipt = MetadataSubmission(1, 1, session.incarnation, object(), 0)
        rt._hold_caches = Mock(return_value=object())
        ctrl.jump(NOW + 18 * 3600)
        ctx = rt.context = rt._context(receipt)
        ctx.staged_focus, ctx.staged_bookmark = ctrl.selection.anchor, ctrl.bookmark()
        ctx.right_boundary = NOW + DAY_SECONDS
        c = FakeClient()
        start = NOW + 16 * 3600
        c.windows = [[guide(start=start+i*DAY_BATCH, duration=DAY_BATCH)] for i in range(4)]
        if incomplete:
            c.windows[1] = MetadataError('response_too_large')
        snap = load_metadata(c, time_s=start, guide_windows=DAY_SLOTS)
        src = IndexInput(snap.events.items, snap.channels.items, snap.namespace, snap.version,
                         snap.horizon, snap.fetched_at, 1, receipt.ticket, receipt.owner, 1)
        rt.result = IndexedLoadResult(1, start, DAY_SLOTS, snap, None, len(c.calls), 1, receipt, src,
                                      None if incomplete else build_index(src))
        return w, rt, ctx

    def test_staged_preload_holds_result_for_live_watch_then_resumes(self):
        w, runtime, _ = self.staged()
        result = runtime.result
        w._playback_ui.live_pending = True
        self.assertFalse(runtime._consume())
        self.assertIs(runtime.result, result)
        w._live_session.apply.assert_not_called()
        w._playback_ui.live_pending = False
        runtime._consume()
        w._live_session.apply.assert_called_once_with(result)

    def test_staged_preload_never_moves_focus_after_reversal_outside_overlap(self):
        w, rt, _ = self.staged()
        w.guide.jump(NOW + 15 * 3600)
        old = w.guide.bookmark()
        self.assertFalse(rt._consume())
        self.assertEqual(w.guide.bookmark(), old)
        self.assertIsNone(w._intended_anchor)
        w._live_session.begin.assert_not_called()
        self.assertIsNone(rt.context)

    def test_staged_right_crossing_is_tied_to_the_full_bookmark(self):
        w, rt, ctx = self.staged()
        horizon = rt.result.snapshot.horizon
        ctx.queued_right_from = w.guide.bookmark()
        self.assertEqual(rt._staged_anchor(ctx, horizon), NOW + DAY_SECONDS)
        w.guide.jump(NOW + 19 * 3600)
        self.assertEqual(rt._staged_anchor(ctx, horizon), w.guide.selection.anchor)

    def test_failed_staged_day_keeps_current_guide_and_switches_to_compact(self):
        w, rt, _ = self.staged(incomplete=True)
        old = w.guide.bookmark()
        self.assertFalse(rt._consume())
        self.assertFalse(rt._prefer_day)
        self.assertEqual(rt._next_edge_attempt, 0.0)
        self.assertIsNone(rt._request)
        self.assertEqual(w.guide.bookmark(), old)
        w._live_session.begin.assert_not_called()

    def test_queued_boundary_on_failed_stage_tries_one_compact_window(self):
        w, rt, ctx = self.staged(incomplete=True)
        ctx.queued_right_from = w.guide.bookmark()
        self.assertFalse(rt._consume())
        self.assertFalse(rt._prefer_day)
        self.assertEqual(rt._request[-3:], (NOW + DAY_SECONDS, NOW + DAY_SECONDS, True))
        w._live_session.begin.assert_not_called()

    def test_refresh_settings_are_bounded(self):
        self.assertEqual([86400, 86400, 43200, 21600, 0, 86400],
                         [refresh_interval(v) for v in ('','24','12','6','0','99999')])

class GuideNowFollowTests(unittest.TestCase):
    def controller(self):
        from channels_dvr.models import Channel, ChannelKey, Event
        repo = DevelopmentRepository(NOW+10, (NOW,NOW+DAY_SECONDS))
        a,b=ChannelKey('d','s','1'),ChannelKey('d','s','2')
        repo.channels=(Channel(a,'1','One'), Channel(b,'2','Two'))
        repo.events=(Event('first', b, NOW, NOW+1800,'First'),
                     Event('long', b, NOW+1800, NOW+10800,'Long'),
                     Event('next', b, NOW+10800, NOW+12600,'Next'))
        guide = GuideController(repo)
        guide.vertical(1)
        return guide,b

    def test_advances_at_each_half_hour_and_preserves_channel_and_visible_airing(self):
        from channels_dvr.guide_now_follow import advance
        guide, b = self.controller()
        self.assertFalse(advance(guide,NOW+1799))
        self.assertTrue(advance(guide,NOW+1800))
        self.assertEqual((guide.viewport, guide.selection.channel, guide.selection.event_id),
                         (NOW+1800,b,'long'))
        self.assertTrue(advance(guide,NOW+3600))
        self.assertEqual((guide.viewport, guide.selection.event_start, guide.selection.anchor),
                         (NOW+3600,NOW+1800,NOW+3600))
        self.assertFalse(advance(guide,NOW+3601))
        guide.jump(NOW+14400)
        self.assertFalse(advance(guide,NOW+7200))
        self.assertEqual(guide.viewport,NOW+14400)

    def test_pane_and_input_defer_and_horizon_request_is_bounded(self):
        from channels_dvr.guide_now_follow import GuideNowFollow
        guide,_=self.controller()
        runtime=NS(ready=True,_last_input=0,context=None,_request=None,request=Mock())
        w=NS(view='Guide',_live_session=NS(incarnation=object()),_route=NS(parent=None),
             _development_blocked=None,guide=guide,_guide_runtime=runtime,
             _chrome=NS(guide_region='pane'),_metadata_loader=NS(work_quiet=True),
             _owns_playback_foreground=lambda:True,utc_now=lambda:NOW+DAY_SECONDS)
        clock=GuideNowFollow()
        self.assertFalse(clock.poll(w,100))
        w._chrome.guide_region='grid'
        runtime._last_input=99
        self.assertFalse(clock.poll(w,100))
        runtime.request.assert_not_called()
        self.assertFalse(clock.poll(w,102))
        runtime.request.assert_called_once_with(NOW+DAY_SECONDS,focus=NOW+DAY_SECONDS,background=True)
        self.assertFalse(clock.poll(w,105))
        self.assertEqual(runtime.request.call_count,1)
