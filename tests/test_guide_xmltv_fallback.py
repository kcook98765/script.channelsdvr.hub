from types import SimpleNamespace
from threading import Event
from unittest.mock import patch

import unittest

from channels_dvr import guide_xmltv_ui
from channels_dvr.metadata_http import MetadataError
from channels_dvr.models import ChannelKey, Event as Airing

CONFIG = SimpleNamespace(origin='http://192.0.2.1:8089', namespace='test',
                         expected_version='2026.08.07.0346')
SELECTED = Airing('unknown', ChannelKey('test', 'source', 'channel'), 10, 20, 'Title')


class GuideXmltvFallbackTest(unittest.TestCase):
    def test_export_shrinks_but_preserves_byte_and_request_budgets(self):
        stop = Event()
        with patch.object(guide_xmltv_ui, 'ChannelsMetadataClient') as factory:
            client = factory.return_value
            client.guide_xmltv.side_effect = [MetadataError('response_too_large')] * 2 + [
                b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE tv SYSTEM "xmltv.dtd">\n<tv/>']
            page, duration = guide_xmltv_ui._receive(CONFIG, SELECTED, 100, stop)
            assert duration == 21600
            assert page.requested_range == (100, 21700)
            assert [entry.args[0] for entry in client.guide_xmltv.call_args_list] == [
                1209600, 86400, 21600]
            assert factory.call_args.kwargs['max_bytes'] == 8 * 1024 * 1024
            assert factory.call_args.kwargs['request_budget'] == 5
            client.verify_status.assert_called_once()

    def test_export_tries_no_extra_requests_after_unsuitable_error(self):
        for code in ('response_too_large', 'content_type', 'response_timeout'):
            with self.subTest(code=code), patch.object(guide_xmltv_ui, 'ChannelsMetadataClient') as factory:
                client = factory.return_value
                client.guide_xmltv.side_effect = MetadataError(code)
                with self.assertRaisesRegex(MetadataError, code):
                    guide_xmltv_ui._receive(CONFIG, SELECTED, 100, Event())
                self.assertEqual(client.guide_xmltv.call_count, 4 if code == 'response_too_large' else 1)
                if code == 'response_too_large':
                    self.assertEqual(client.guide_xmltv.call_args.args, (3600,))

    def test_export_cancellation_stops_fallback(self):
        stop = Event()
        def cancelled(_duration):
            stop.set()
            raise MetadataError('response_too_large')
        with patch.object(guide_xmltv_ui, 'ChannelsMetadataClient') as factory:
            client = factory.return_value
            client.guide_xmltv.side_effect = cancelled
            assert guide_xmltv_ui._receive(CONFIG, SELECTED, 100, stop) is None
            client.guide_xmltv.assert_called_once()
