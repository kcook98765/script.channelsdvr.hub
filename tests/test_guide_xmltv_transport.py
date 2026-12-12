from email.message import Message
from io import BytesIO
import unittest
from channels_dvr.metadata_http import ChannelsMetadataClient, MetadataError


class Response:
    def __init__(self, data, content, status=200, enc=None):
        self.f = BytesIO(data)
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = content
        if enc:
            self.headers['Content-Encoding'] = enc

    def read1(self, amount):
        return self.f.read(amount)

    def close(self):
        self.f.close()


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request.full_url, request.get_method(), request.get_header('Accept')))
        return self.responses.pop(0)


def status():
    return Response(b'{"version":"2026.12.10.1340"}', 'application/json')


class XmltvGuideTransport(unittest.TestCase):
    def client(self, transport, max_bytes=1024):
        return ChannelsMetadataClient('http://192.0.2.1:8089', namespace='test',
            expected_version='2026.08.07.0346', max_bytes=max_bytes, request_budget=2, opener=transport)

    def test_xmltv_requires_status_and_uses_fixed_get_with_bounded_duration(self):
        xml = b'<tv></tv>'
        transport = Opener(status(), Response(xml, 'application/xml; charset=utf-8'))
        client = self.client(transport)
        with self.assertRaisesRegex(MetadataError, 'identity_not_verified'):
            client.guide_xmltv()
        self.assertEqual(transport.requests, [])
        client.verify_status()
        with self.assertRaisesRegex(MetadataError, 'invalid_argument'):
            client.guide_xmltv(1209601)
        self.assertEqual(client.guide_xmltv(), xml)
        self.assertEqual(transport.requests[-1],
            ('http://192.0.2.1:8089/devices/ANY/guide/xmltv?duration=1209600', 'GET', 'application/xml, text/xml'))

    def test_xmltv_rejects_wrong_type_encoding_redirect_and_oversize(self):
        for reply, expected in (
            (Response(b'<tv/>', 'application/json'), 'content_type'),
            (Response(b'<tv/>', 'text/xml', 302), 'redirect_refused'),
            (Response(b'<tv/>', 'text/xml', enc='gzip'), 'content_encoding'),
            (Response(b'x'*1025, 'text/xml'), 'response_too_large'),
        ):
            with self.subTest(expected=expected):
                transport = Opener(status(), reply)
                client = self.client(transport)
                client.verify_status()
                with self.assertRaisesRegex(MetadataError, expected):
                    client.guide_xmltv(86400)
                self.assertTrue(reply.f.closed)


if __name__ == '__main__':
    unittest.main()
