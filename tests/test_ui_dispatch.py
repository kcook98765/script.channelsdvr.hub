"""Plain callback mailbox bounds, ordering and owner affinity."""

from threading import Thread
import unittest

from channels_dvr.ui_dispatch import GUIDE_BURST_LIMIT, GUIDE_DIRECTION_MAX_AGE, UiDispatcher


class UiDispatcherTests(unittest.TestCase):
    def guide_queue(self):
        self.now = 10.0
        queue = UiDispatcher(guide_directions=(1, 2, 3, 4), back_actions=(10, 92), clock=lambda: self.now)
        queue.set_guide_grid(('guide', 'grid'))
        return queue

    def test_guide_burst_keeps_newest_moves_and_click_barrier(self):
        queue = self.guide_queue()
        for _ in range(40):
            queue.post(('action', 2))
        queue.post(('action', 1))  # A recent reversal survives the held direction.
        queue.post(('click', 100))
        queue.post(('action', 4))
        self.assertEqual(list(queue.dispatch()), [('guide_direction', 2)] * (GUIDE_BURST_LIMIT - 1)
                         + [('guide_direction', 1), ('click', 100), ('guide_direction', 4)])
        self.assertEqual(queue.dropped, 41 - GUIDE_BURST_LIMIT)

    def test_aged_directions_expire_but_recent_tap_and_click_still_dispatch(self):
        queue = self.guide_queue()
        queue.post(('action', 2))
        queue.post(('action', 2))
        self.now += GUIDE_DIRECTION_MAX_AGE + .01
        queue.post(('action', 1))
        queue.post(('click', 100))
        self.assertEqual(list(queue.dispatch()), [('guide_direction', 1), ('click', 100)])
        self.assertEqual(queue.dropped, 2)

    def test_back_revokes_the_run_even_after_the_owner_takes_it(self):
        queue = self.guide_queue()
        for _ in range(GUIDE_BURST_LIMIT):
            queue.post(('action', 2))
        active = queue.dispatch()
        self.assertEqual(next(active), ('guide_direction', 2))
        queue.post(('action', 2))
        queue.post(('action', 92))
        self.assertEqual(list(active), [])
        self.assertEqual(list(queue.dispatch()), [('action', 92)])

    def test_back_keeps_click_order_and_directions_before_the_click(self):
        queue = self.guide_queue()
        for command in (('action', 1), ('click', 100), ('action', 2), ('action', 10)):
            queue.post(command)
        self.assertEqual(list(queue.dispatch()), [('guide_direction', 1), ('click', 100), ('action', 10)])

    def test_grid_commands_cannot_follow_focus_out_or_return_to_same_visit(self):
        queue = self.guide_queue()
        queue.post(('action', 2))
        queue.leave_guide_grid()
        queue.post(('action', 2))
        queue.set_guide_grid(('guide', 'grid'))
        queue.post(('action', 1))
        self.assertEqual(list(queue.dispatch()), [('action', 2), ('guide_direction', 1)])

    def test_fifo_bounds_and_drain_budget(self):
        queue = UiDispatcher()
        for index in range(128):
            self.assertTrue(queue.post(("action", index)))
        self.assertFalse(queue.post(("click", 100)))
        self.assertEqual(queue.dropped, 1)
        self.assertEqual(queue.drain(), tuple(("action", i) for i in range(16)))
        self.assertTrue(queue.post(("initialize", None)))
        remaining = []
        for _ in range(8):
            remaining.extend(queue.drain())
        self.assertEqual(remaining[-1], ("initialize", None))
        self.assertEqual(queue.drain(), ())

    def test_background_posts_owner_drains_and_close_invalidates(self):
        queue = UiDispatcher()
        errors = []
        def worker():
            queue.post(("click", 100))
            for operation in (queue.drain, queue.close):
                try:
                    operation()
                except RuntimeError:
                    errors.append("owner")
        thread = Thread(target=worker)
        thread.start()
        thread.join()
        self.assertEqual(errors, ["owner", "owner"])
        self.assertEqual(queue.drain(), (("click", 100),))
        queue.post(("action", 4))
        queue.close()
        queue.close()
        self.assertFalse(queue.post(("click", 100)))
        self.assertEqual(queue.drain(), ())

    def test_plain_commands_and_budget_validation(self):
        queue = UiDispatcher()
        for command in (("other", 1), ("initialize", 1), ("click", object()),
                        ("action", True), ["click", 100]):
            with self.assertRaises(ValueError):
                queue.post(command)
        for budget in (0, 17, True):
            with self.assertRaises(ValueError):
                queue.drain(budget)

    def test_transition_skips_already_popped_and_not_yet_popped_input(self):
        queue = UiDispatcher()
        for _ in range(20):
            queue.post(('action', 92))
        current = queue.dispatch()
        self.assertEqual(next(current), ('action', 92))
        queue.fence_input()
        self.assertEqual(list(current), [])
        queue.post(('action', 3))
        self.assertEqual(list(queue.dispatch()), [('action', 3)])

    def test_modal_and_reinitialization_do_not_replay_parent_input(self):
        queue = UiDispatcher()
        queue.post(('action', 92))
        with queue.modal_input():
            self.assertFalse(queue.post(('action', 92)))
            self.assertEqual(list(queue.dispatch()), [])
        queue.post(('action', 92))
        queue.post(('initialize', None))
        self.assertEqual(list(queue.dispatch()), [('initialize', None)])

    def test_matrix_close_blocks_activation_burst_until_quiet_but_keeps_back(self):
        queue = self.guide_queue()
        with queue.modal_input(), queue.matrix_confirmation_input() as current:
            self.assertTrue(current())
        for _ in range(6):
            self.now += .2
            queue.note_raw_activation()
            self.assertFalse(queue.post(('chrome', None)))
        self.assertTrue(queue.post(('action', 92)))
        self.assertFalse(current())
        self.assertEqual(list(queue.dispatch()), [('action', 92)])
        self.now += 1
        self.assertTrue(queue.post(('chrome', None)))
        self.assertEqual(list(queue.dispatch()), [('chrome', None)])

    def test_full_mailbox_does_not_shed_window_lifecycle(self):
        queue = UiDispatcher()
        for _ in range(128):
            self.assertTrue(queue.post(('action', 92)))
        self.assertTrue(queue.post(('initialize', None)))
        self.assertEqual(list(queue.dispatch()), [('initialize', None)])
