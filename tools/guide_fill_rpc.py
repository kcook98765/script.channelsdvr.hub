"""Bounded JSON-RPC over Kodi's loopback TCP stream in the Guide fixture."""

import codecs
import json
import socket
from time import monotonic

_TIMEOUT = 3
_MAX_BYTES = 1024 * 1024


class RpcError(AssertionError):
    pass


def rpc(method, **params):
    request_id = 1  # Each connection has exactly one outstanding request.
    body = json.dumps(dict(jsonrpc='2.0', id=request_id, method=method, params=params)).encode()
    utf8 = codecs.getincrementaldecoder('utf-8')()
    decoder = json.JSONDecoder()
    received = 0
    pending = ''
    deadline = monotonic() + _TIMEOUT
    with socket.create_connection(('127.0.0.1', 9090), timeout=_TIMEOUT) as client:
        client.sendall(body)
        while received < _MAX_BYTES:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            client.settimeout(remaining)
            packet = client.recv(min(65536, _MAX_BYTES - received))
            if not packet:
                break
            received += len(packet)
            pending = (pending + utf8.decode(packet)).lstrip(' \t\r\n')
            while pending:
                try:
                    message, end = decoder.raw_decode(pending)
                except json.JSONDecodeError:
                    break
                pending = pending[end:].lstrip(' \t\r\n')
                if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
                    raise RpcError((method, 'Invalid JSON-RPC message', message))
                if ('id' not in message and isinstance(message.get('method'), str)
                        and 'result' not in message and 'error' not in message):
                    continue  # Kodi publishes asynchronous player events on this stream.
                if (type(message.get('id')) is not int or message['id'] != request_id
                        or 'method' in message or ('result' in message) == ('error' in message)):
                    raise RpcError((method, 'Unexpected JSON-RPC response', message))
                if 'error' in message:
                    raise RpcError((method, message['error']))
                return message['result']
    raise OSError(f'Incomplete Kodi JSON-RPC response for {method} ({received} bytes)')
