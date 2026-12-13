from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr.guide import GuideController
from channels_dvr.guide_channel_picker import ChannelPickerFlow, digit, next_prefix, prefix_matches
from channels_dvr.models import Channel, ChannelKey, Event
from channels_dvr.ui_chrome import BACK, CONTENT
from test_guide import repository


def channel(number, ident=None):
    return Channel(ChannelKey('test', 'fixture', ident or number), number, 'Channel '+number)


class ChannelPickerTests(unittest.TestCase):
    def test_three_digits_and_kodi_action_ids(self):
        self.assertEqual([digit(n) for n in range(58, 68)], list('0123456789'))
        for value in (False, None, '59', 57, 68):
            self.assertIsNone(digit(value))
        self.assertEqual(next_prefix('10','3'), '103')
        self.assertEqual(next_prefix('103','8'), '8')

    def test_shortlist_ranks_exact_but_preserves_distinct_number_duplicates(self):
        lineup = tuple(channel(x) for x in ('207', '207.1','208','207.2','20','120'))
        alt = channel('20', 'different')
        self.assertEqual(prefix_matches((*lineup, alt), '20'),
                         ((lineup[4], alt, *lineup[:4]),6))
        self.assertEqual(prefix_matches(lineup,'99'), ((),0))
        self.assertEqual(prefix_matches(lineup,''), ((),0))
        decimals=tuple(channel(x) for x in ('28.1','28.2','128'))
        self.assertEqual(prefix_matches(decimals,'28'), (decimals[:2],2))
        four=tuple(channel(x) for x in ('2014','2019','2031'))
        self.assertEqual(prefix_matches(four,'201'), (four[:2],2))

        wide = tuple(channel(str(k)) for k in range(100,201))
        matches,total=prefix_matches(wide,'1')
        self.assertEqual((len(matches),total),(48,100))

    def test_focus_channel_preserves_the_time_window_and_never_leaves_projection(self):
        repo = repository()
        repo.channels = tuple(replace(c,number=str(101+i)) for i,c in enumerate(repo.channels))
        target=repo.channels[-1]
        repo.events=tuple(Event(str(i),c.key,3600,7200,'Show') for i,c in enumerate(repo.channels))
        g=GuideController(repo)
        g.jump(4100)
        before=g.selection.anchor,g.viewport
        self.assertTrue(g.focus_channel(target.key))
        self.assertEqual(g.selection.channel,target.key)
        self.assertEqual((g.selection.anchor,g.viewport),before)
        self.assertEqual(g.selected_event().channel,target.key)
        self.assertGreater(g.top,0)
        g.set_group('Subset')
        hidden=next(c.key for c in repo.channels if c not in g.channels)
        before=g.bookmark()
        self.assertFalse(g.focus_channel(hidden))
        self.assertEqual(g.bookmark(),before)

    def window(self):
        repo=repository()
        guide=GuideController(repo)
        return SimpleNamespace(view='Guide',guide=guide,
            _chrome=SimpleNamespace(guide_region='grid',focus=lambda:CONTENT,layout=object()),
            _large_exercise=None,_development_blocked=None,_guide_runtime=SimpleNamespace(ready=True,revision=0),
            _route=object(),_owns_playback_foreground=lambda:True,
            _playback_ui=Mock(),_guide_input=Mock(),render=Mock())

    @patch('channels_dvr.guide_channel_picker.choose')
    def test_owner_batches_initial_digits_and_fences_back_and_stale_returns(self, choose):
        w=self.window()
        f=ChannelPickerFlow(w,Mock())
        old=w.guide.bookmark()
        f.capture(59)
        f.capture(58)
        f.capture(61)
        self.assertEqual(f.pending,'103')
        self.assertTrue(f.capture(BACK))
        f.open_pending()
        choose.assert_not_called()
        self.assertEqual(w.guide.bookmark(),old)
        w._chrome.guide_region='pane'
        self.assertFalse(f.capture(59))
        w._chrome.guide_region='grid'
        f.capture(59)
        f.capture(58)
        f.capture(61)
        def stale(*args):
            w._guide_runtime.revision+=1
            return w.guide.channels[-1].key
        choose.side_effect=stale
        f.open_pending()
        self.assertEqual(choose.call_args.args[-1],'103')
        self.assertEqual(w.guide.bookmark(),old)
        choose.side_effect=None
        choose.return_value=w.guide.channels[-1].key
        f.capture(59)
        f.open_pending()
        self.assertEqual(w.guide.selection.channel,w.guide.channels[-1].key)
        w._playback_ui.cancel.assert_called()
        w.render.assert_called_once()
