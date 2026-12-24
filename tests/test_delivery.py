"""Local deterministic tests for the Direct build. No live URLs or audio."""
import collections
import gzip
import io
import ssl
import threading
import unittest
from unittest.mock import MagicMock
from delivery import classify, request_headers, fetch, MEDIA

SEG = 'https://' + MEDIA + '/storage/abc/data006.m4s?example=1'
CORS = {'Access-Control-Allow-Origin': 'https://soundcloud.com'}


class Reply:
    def __init__(self, data, code=200, size=None, **headers):
        self.status = code
        self.headers = {**CORS, 'Content-Type': 'application/octet-stream', 'ETag': '"version-1"',
                        'Accept-Ranges': 'bytes', 'Content-Length': str(size if size is not None else len(data)),
                        **headers}
        self.wire = io.BytesIO(data)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def getheaders(self):
        return self.headers.items()

    def read1(self, n):
        return self.wire.read(n)

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.wire.close()


class TestDelivery(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.events = collections.Counter()
        self.conns = []

    def run_fetch(self, *replies, static=False):
        data = iter(replies)
        def opener(port, host, timeout):
            self.assertEqual(port, 52345)
            self.assertEqual(host, 'widget.sndcdn.com' if static else MEDIA)
            self.assertLessEqual(timeout, 3)
            conn = MagicMock()
            conn.getresponse.side_effect = [next(data)]
            self.conns.append(conn)
            return conn
        def count(key): self.events[key] += 1
        return fetch('https://widget.sndcdn.com/test.js' if static else SEG,
                     'static' if static else 'media', {}, 52345, self.stop, count, opener)

    def test_exact_media(self):
        self.assertEqual(classify(SEG),'media')
        self.assertEqual(classify(SEG.replace('data006.m4s','init.mp4')),'media')
        self.assertEqual(classify(SEG.replace('data006.m4s','playlist.m3u8')),'media')
        self.assertEqual(classify('https://a-v2.sndcdn.com/assets/assets.js'),'static')
        self.assertEqual(classify('https://style.sndcdn.com/x.css'),'static')

    def test_unknown_origin_or_method_stays_with_browser(self):
        for uri in (SEG.replace('https:','http:'), SEG.replace(MEDIA, MEDIA+'.example.org'),
                    SEG.replace(MEDIA, 'user@'+MEDIA), SEG.replace(MEDIA, MEDIA+':9443'),
                    SEG.replace('data006.m4s','data.m4s'),SEG.replace('data006.m4s','license'),
                    SEG.replace(MEDIA,'localhost'),SEG.replace('/storage/','//storage/'),
                    'https://secure.soundcloud.com/web-auth','https://api-v2.soundcloud.com/session',
                    'https://widget.sndcdn.com/a.js#fragment','https://a-v2.sndcdn.com/a.js'+'x'*16400):
            self.assertIsNone(classify(uri))
        self.assertIsNone(classify(SEG,'POST'))

    def test_no_credentials_or_foreign_origins(self):
        normal = [('Origin','https://soundcloud.com'), ('Accept','*/*'), ('Referer','https://soundcloud.com/user')]
        for k in ('Cookie','authorization','RANGE','Proxy-authorization','If-Range'):
            self.assertIsNone(request_headers(normal+[(k,'private')], 'media'))
        self.assertIsNone(request_headers([('Origin','https://example.com')],'static'))
        self.assertIsNone(request_headers([], 'media'))
        self.assertIsNone(request_headers([('Accept','type\r\nx-other: illegal')], 'static'))
        self.assertNotIn('referer',request_headers(normal,'media'))

    def test_partial_resume(self):
        r = self.run_fetch(Reply(b'abc',size=6),Reply(b'def',206,**{'Content-Range':'bytes 3-5/6'}))
        self.assertEqual(r[0],b'abcdef')
        self.assertIn('Content-Length: 6', r[1])
        self.assertIn('Access-Control-Allow-Origin: https://soundcloud.com',r[1])
        self.assertNotIn('Content-Range', r[1])
        headers = self.conns[1].request.call_args.kwargs['headers']
        self.assertEqual(headers,{'range':'bytes=3-', 'if-range':'"version-1"'})
        self.assertEqual(self.events,{'retry':1,'resumed':1})
        self.assertTrue(all(c.close.called for c in self.conns))

    def test_changed_etag(self):
        self.assertIsNone(self.run_fetch(Reply(b'abc',size=6),
            Reply(b'def',206,**{'Content-Range':'bytes 3-5/6','ETag':'"version-2"'})))

    def test_wrong_range(self):
        for span in ['bytes 2-5/6','bytes 3-6/7','bytes 2-4/6','bytes 3-4/6','other']:
            self.assertIsNone(self.run_fetch(Reply(b'abc',size=6),Reply(b'def',206,**{'Content-Range':span})))

    def test_fresh_reply_replaces_prefix(self):
        self.assertEqual(self.run_fetch(Reply(b'abc',size=6),
            Reply(b'full',ETag='"new"'))[0], b'full')

    def test_timeout_and_bounded_retries(self):
        self.assertEqual(self.run_fetch(TimeoutError(),Reply(b'new'))[0],b'new')
        self.assertIsNone(self.run_fetch(*[TimeoutError() for _ in range(4)]))
        self.assertEqual(len(self.conns),6)

    def test_no_retry_on_certificate_or_auth_failure(self):
        for bad in [ssl.SSLCertVerificationError('bad cert'), Reply(b'error',403), Reply(b'redirect',302),
                    Reply(b'too many requests',429), Reply(b'data',**{'Set-Cookie':'example=1'}),
                    Reply(b'html',**{'Content-Type':'text/html'}),Reply(b'big',size=8*1024*1024)]:
            self.assertIsNone(self.run_fetch(bad))
        self.assertEqual(self.events['retry'],0)

    def test_gzip_static(self):
        raw=b'// static asset'
        data=gzip.compress(raw)
        body,headers=self.run_fetch(Reply(data,**{'Content-Type':'application/javascript','Content-Encoding':'gzip'}),
                                    static=True)
        self.assertEqual(body,raw)
        self.assertNotIn('Content-Encoding',headers)
        self.assertIn('Content-Length: '+str(len(raw)),headers)

    def test_stopped(self):
        self.stop.set()
        self.assertIsNone(self.run_fetch(Reply(b'data')))
        self.assertFalse(self.conns)


if __name__ == '__main__':
    unittest.main()
