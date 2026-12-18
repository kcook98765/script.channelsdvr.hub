"""Exercise the inert-label contract and bounds used in the Kodi Guide."""
import unicodedata
import unittest

from channels_dvr.pass_browser import _short_inert, display_text
from channels_dvr.ui_text import FALLBACK


def slow(value):
    replacements = {"[": "［", "]": "］"}
    return "".join(" " if unicodedata.category(c).startswith("C") else replacements.get(c, c)
                   for c in value).strip()


class InertLabelTests(unittest.TestCase):
    def test_fast_ascii_matches_the_previous_scrubber_for_every_character(self):
        for code in range(128):
            with self.subTest(code=code):
                label = 'left' + chr(code) + 'right'
                self.assertEqual(display_text(label, 256), slow(label))
        self.assertIsNone(display_text('\x00\x7f   ', 256))

    def test_unicode_controls_marks_and_literal_brackets_preserve_behavior(self):
        raw = " Café [UPPERCASE] \u200d\u200f𐍈 \ue000\x00e\u0301 \u3000📺 "
        self.assertEqual(display_text(raw, len(raw)), slow(raw))
        self.assertEqual(display_text(raw * 30, 2000), slow(raw * 30))
        self.assertIsNone(display_text(None, 80))

    def test_cache_retains_only_small_bounded_sanitized_prefixes(self):
        _short_inert.cache_clear()
        self.addCleanup(_short_inert.cache_clear)
        raw = "Xé [danger]" + 'tail' * 250
        first, second = dict(FALLBACK, truncated='…1'), dict(FALLBACK, truncated='…2')
        self.assertEqual(display_text(raw, 5, first), slow(raw[:5]) + '…1')
        self.assertEqual(display_text(raw, 5, second), slow(raw[:5]) + '…2')
        self.assertEqual(_short_inert.cache_info().hits, 1)
        self.assertEqual(_short_inert.cache_info().currsize, 1)
        display_text(raw, 400)
        self.assertEqual(_short_inert.cache_info().currsize, 1)
        for n in range(600):
            display_text(f'é label {n}', 40)
        self.assertEqual(_short_inert.cache_info().currsize, 512)
