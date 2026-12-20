"""Offline checks of the isolated Guide fill driver's observation protocol."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from guide_fill_rpc import RpcError, rpc
from test_kodi_guide_fill import (FRESH_SUFFIX, GUIDE_PATH, HTTP_TRACE, JOBS_PATH,
                                  SLOT, fixture_route, verify_record_refresh, write_timestamp)


class KodiRpcFixtureTests(unittest.TestCase):
    @staticmethod
    def response(*packets):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.recv.side_effect = packets
        return connection

    def test_notifications_and_fragmented_utf8_precede_the_matching_reply(self):
        change = ('{"jsonrpc":"2.0","method":"Player.OnAVChange",'
                  '"params":{"title":"Émission"}}').encode()
        split = change.index(b'\xc3') + 1
        player = b'{"jsonrpc":"2.0","method":"Player.OnPlay"}'
        reply = b'{"jsonrpc":"2.0","id":1,"result":{"item":{"file":"fixture.ts"}}}'
        connection = self.response(b' \r\n' + change[:split], change[split:] + player + reply[:18], reply[18:])
        with patch('guide_fill_rpc.socket.create_connection', return_value=connection) as connect:
            result = rpc('Player.GetItem', playerid=1, properties=['file'])
        self.assertEqual(result, {'item': {'file': 'fixture.ts'}})
        connect.assert_called_once_with(('127.0.0.1', 9090), timeout=3)
        self.assertEqual(json.loads(connection.sendall.call_args.args[0]),
                         {'jsonrpc': '2.0', 'id': 1, 'method': 'Player.GetItem',
                          'params': {'playerid': 1, 'properties': ['file']}})

    def test_response_errors_and_unexpected_ids_are_not_skipped(self):
        for response in ({'id': 1, 'error': {'code': -32602}},
                         {'id': 2, 'result': 'wrong response'},
                         {'id': True, 'result': 'wrong id type'},
                         {'method': 'Player.OnStop', 'result': 'not a notification'}):
            with self.subTest(response=response), patch(
                    'guide_fill_rpc.socket.create_connection',
                    return_value=self.response(json.dumps(dict(jsonrpc='2.0', **response)).encode())):
                with self.assertRaises(RpcError):
                    rpc('Player.Stop')

    def test_eof_after_notification_and_partial_reply_is_an_incomplete_response(self):
        connection = self.response(b'{"jsonrpc":"2.0","method":"Player.OnStop"}',
                                   b'{"jsonrpc":"2.0","id":1,"res', b'')
        with patch('guide_fill_rpc.socket.create_connection', return_value=connection):
            with self.assertRaisesRegex(OSError, 'Incomplete Kodi JSON-RPC'):
                rpc('Player.Stop')


class RecordRefreshFixtureTests(unittest.TestCase):
    def test_latch_records_event_time_independently_of_file_mtime(self):
        with TemporaryDirectory() as temporary, patch('test_kodi_guide_fill.time_ns', return_value=123):
            marker = Path(temporary) / 'record-refresh-release'
            self.assertEqual(write_timestamp(marker), 123)
            self.assertEqual(int(marker.read_text()), 123)
            self.assertEqual(list(marker.parent.iterdir()), [marker])

    def test_fresh_title_marks_the_same_exact_airing(self):
        opening = 1800000000
        target = opening + 2 * SLOT
        request = f'{GUIDE_PATH}?time={target}&duration={SLOT}&raw=false'
        status, original = fixture_route(request, opening, False)
        fresh_status, fresh = fixture_route(request, opening, False, fresh=True)
        self.assertEqual((status, fresh_status, len(original), len(fresh)), (200, 200, 2, 2))
        for first, latest in zip(original, fresh):
            self.assertEqual(first['Channel'], latest['Channel'])
            airing, = first['Airings']
            refreshed, = latest['Airings']
            self.assertEqual(refreshed, dict(airing, Title=airing['Title'] + FRESH_SUFFIX))

    def test_canonical_receipt_requires_all_windows_and_jobs_released_after_observation(self):
        target = 1800000000
        rows = [
            dict(phase='refresh', status=200, rows=2, arrived_ns=slot + 1, sent_ns=slot + 2,
                 target=f'{GUIDE_PATH}?time={target + slot * SLOT}&duration={SLOT}&raw=false')
            for slot in range(4)
        ]
        rows.append(dict(phase='refresh', status=200, rows=0, arrived_ns=6, sent_ns=9, target=JOBS_PATH))
        with TemporaryDirectory() as temporary:
            home = Path(temporary)
            path = home / HTTP_TRACE
            path.write_text(''.join(json.dumps(row) + '\n' for row in reversed(rows)))
            verify_record_refresh(home, target, 7, 8, 9, 10)
            with self.assertRaises(AssertionError):
                verify_record_refresh(home, target, 7, 9, 9, 10)
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows[1:]))
            with self.assertRaises(AssertionError):
                verify_record_refresh(home, target, 7, 8, 9, 10)
