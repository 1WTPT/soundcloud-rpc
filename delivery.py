"""Retry incomplete public assets and SoundCloud HLS segments inside WebView2.

No remote API, downloaded tracks, proxy certificates or account access. Requests
with credentials, user-specified byte ranges or unknown origins stay in WebView2.
"""
from __future__ import annotations

import collections
import gzip
import http.client
import re
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

MEDIA = 'playback.media-streaming.soundcloud.cloud'
STATIC = {'a-v2.sndcdn.com', 'style.sndcdn.com', 'widget.sndcdn.com', 'secure.sndcdn.com'}
ORIGINS = {'https://soundcloud.com', 'https://www.soundcloud.com',
           'https://w.soundcloud.com', 'https://secure.soundcloud.com'}
FORWARD = {'accept', 'origin', 'user-agent'}
BLOCKED = {'cookie', 'authorization', 'proxy-authorization', 'range', 'if-range'}
RESPONSE = {'content-type', 'cache-control', 'expires', 'etag', 'last-modified',
            'vary', 'timing-allow-origin', 'access-control-allow-origin',
            'access-control-allow-credentials', 'access-control-expose-headers',
            'cross-origin-resource-policy', 'x-content-type-options',
            'content-security-policy'}
MEDIA_PATH = re.compile(r'/(?:data[0-9]{1,7}\.m4s|init\.mp4|(?:playlist|master)\.m3u8)\Z')
CRANGE = re.compile(r'bytes (\d+)-(\d+)/(\d+)\Z')
TLS = ssl.create_default_context()
TLS.set_alpn_protocols(['http/1.1'])


def classify(uri, method='GET'):
    if method != 'GET' or len(uri) > 16384 or not uri.startswith('https://'):
        return
    if any(c in uri for c in ('\r', '\n', '\\', '#', '\x00')):
        return
    try:
        parsed = urlsplit(uri)
        host = parsed.netloc
        if not parsed.path.startswith('/') or parsed.path.startswith('//'):
            return
        if host == MEDIA and MEDIA_PATH.search(parsed.path):
            return 'media'
        if host in STATIC and parsed.path.endswith(('.css', '.js')):
            return 'static'
    except ValueError:
        return


def request_headers(pairs, kind):
    result = {}
    for key, value in pairs:
        key = key.lower()
        if key in BLOCKED:
            return
        if key == 'origin' and value not in ORIGINS:
            return
        if key in FORWARD:
            if '\r' in value or '\n' in value or len(value) > 2048:
                return
            result[key] = value
    if kind == 'media' and 'origin' not in result:
        return
    result['accept-encoding'] = 'gzip' if kind == 'static' else 'identity'
    result['connection'] = 'close'
    return result


class Abandon(Exception):
    """Let WebView2 handle e.g. redirects, non-public data and auth errors."""


def connect(port, host, timeout):
    conn = http.client.HTTPSConnection('127.0.0.1', port, timeout=timeout, context=TLS)
    conn.set_tunnel(host, 443)
    return conn


def valid_headers(response, kind):
    if response.getheader('Set-Cookie') or response.getheader('Content-Disposition'):
        raise Abandon()
    mime = response.getheader('Content-Type', '').lower().split(';')[0]
    if kind == 'static' and mime not in {'text/javascript', 'application/javascript',
            'application/x-javascript', 'text/css'}:
        raise Abandon()
    if kind == 'media' and not (mime.startswith(('audio/', 'video/')) or mime in
            {'application/octet-stream', 'application/vnd.apple.mpegurl',
             'application/x-mpegurl', 'application/mp4'}):
        raise Abandon()
    return [(k, v) for k, v in response.getheaders()
            if k.lower() in RESPONSE and '\r' not in v and '\n' not in v]


def fetch(uri, kind, headers, port, stopped, count, opener=connect):
    # One range can only extend the same immutable object. On an unexpected
    # response, discard any previous bytes and let WebView2 handle it.
    parsed = urlsplit(uri)
    path = parsed.path + (('?' + parsed.query) if parsed.query else '')
    limit = 3*1024*1024 if kind == 'media' else 6*1024*1024
    data = bytearray()
    expected = 0
    validator = None
    returned = None
    encoding = ''
    deadline = time.monotonic() + (12 if kind == 'media' else 18)
    for attempt in range(4):
        if stopped.is_set() or time.monotonic() >= deadline:
            break
        fields = headers.copy()
        if data and validator:
            fields.update({'range': f'bytes={len(data)}-', 'if-range': validator})
        else:
            data.clear()
        if attempt:
            count('retry')
        conn = opener(port, parsed.hostname, min(3.0, max(.5, deadline - time.monotonic())))
        try:
            conn.request('GET', path, headers=fields)
            with conn.getresponse() as response:
                if response.status in (502,503,504):
                    raise OSError('temporary server error')
                if response.status not in (200,206):
                    raise Abandon()
                length = int(response.getheader('Content-Length','0'))
                if length > limit or length < 0:
                    raise Abandon()
                if response.status == 200:
                    data.clear()
                    expected = length
                    returned = valid_headers(response, kind)
                    encoding = response.getheader('Content-Encoding','identity').lower()
                    if encoding not in ('identity','gzip'):
                        raise Abandon()
                    etag = response.getheader('ETag', '')
                    validator = (etag if kind == 'media' and encoding == 'identity' and
                        etag.startswith('"') and etag.endswith('"') and expected and
                        response.getheader('Accept-Ranges','').lower() == 'bytes' else None)
                else:
                    cr = CRANGE.fullmatch(response.getheader('Content-Range',''))
                    if (not cr or not validator or not data or response.getheader('ETag') != validator
                            or response.getheader('Content-Encoding','identity').lower() != 'identity'
                            or tuple(map(int,cr.groups())) != (len(data),expected-1,expected)
                            or length != expected-len(data) or response.getheader('Set-Cookie')):
                        raise Abandon()
                # Limit idle time while allowing a large script to keep streaming.
                while not stopped.is_set():
                    if time.monotonic() >= deadline:
                        return
                    part = response.read1(65536)
                    if not part:
                        break
                    data.extend(part)
                    if len(data) > limit:
                        raise Abandon()
                if stopped.is_set():
                    return
                if not data or (expected and len(data) != expected):
                    raise OSError('incomplete response')
                if encoding == 'gzip':
                    import io
                    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
                        body = gz.read(limit+1)
                    if len(body)>limit:
                        raise Abandon()
                else:
                    body = bytes(data)
                if response.status == 206:
                    count('resumed')
                return body, '\r\n'.join(f'{k}: {v}' for k,v in returned) + '\r\nContent-Length: ' + str(len(body))
        except (Abandon, ValueError, ssl.SSLCertVerificationError):
            return
        except (OSError, http.client.HTTPException, EOFError):
            if stopped.wait(.06*(attempt+1)):
                return
        finally:
            conn.close()


class Delivery:
    def __init__(self, port, stopped):
        self.port, self.stopped = port, stopped
        self.pool = ThreadPoolExecutor(max_workers=8,thread_name_prefix='sc-delivery')
        self.stats = collections.Counter()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(24)
        self.attached = False

    def count(self, key, n=1):
        with self.lock:
            self.stats[key] += n

    def install(self, window):
        self.view = window.native.webview
        self.startup_done = False
        self.startup_retries = 0
        self.start_url = str(window.original_url or '')
        if self.view.CoreWebView2 is None:
            self.view.CoreWebView2InitializationCompleted += self.ready
        else:
            self.attach(self.view.CoreWebView2)

    def ready(self, view, args):
        if args.IsSuccess:
            self.attach(view.CoreWebView2)

    def attach(self, core):
        if self.attached:
            return
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2WebResourceContext as Context,
            CoreWebView2WebResourceRequestSourceKinds as Sources)
        for host in STATIC | {MEDIA}:
            core.AddWebResourceRequestedFilter('https://' + host + '/*', Context.All, Sources.All)
        self.core = core
        core.WebResourceRequested += self.request
        core.NavigationStarting += self.navigation
        self.attached = True
        if self.start_url.startswith('https://soundcloud.com/'):
            self.schedule_check()

    def navigation(self, core, args):
        if self.startup_done:
            return
        if str(args.Uri) not in (self.start_url, 'about:blank') and not args.IsRedirected:
            self.startup_done = True
            self.count('startup_left')

    def schedule_check(self):
        timer = threading.Timer(12, self.check_startup)
        timer.daemon = True
        timer.start()

    def check_startup(self):
        if self.stopped.is_set() or self.startup_done:
            return
        from System import Action, String
        from System.Threading.Tasks import Task, TaskScheduler
        def apply(result):
            if self.stopped.is_set() or self.startup_done:
                return
            try:
                if self.core.IsDocumentPlayingAudio or self.startup_retries >= 2:
                    self.startup_done = True
                    self.count('startup_audio')
                    return
                if str(self.core.Source) not in (self.start_url, '', 'about:blank'):
                    self.startup_done = True
                    self.count('startup_left')
                    return
                if not result.IsFaulted and not result.IsCanceled and result.Result == 'true':
                    self.startup_done = True
                    self.count('startup_active')
                    return
                self.startup_retries += 1
                self.count('startup_retry')
                self.core.Navigate(self.start_url)
                if self.startup_retries < 2:
                    self.schedule_check()
            except Exception:
                self.count('ui_errors')
        def run():
            if self.stopped.is_set() or self.startup_done:
                return
            try:
                # An aborted navigation also emits "loaded". Use visible player
                # controls and login state to avoid disrupting a working page.
                check = """!!(document.querySelector('.playControls, form input:focus') ||
                              navigator.userActivation?.hasBeenActive ||
                              [...document.querySelectorAll('audio,video')].some(x=>!x.paused))"""
                self.core.ExecuteScriptAsync(check).ContinueWith(
                    Action[Task[String]](apply), TaskScheduler.FromCurrentSynchronizationContext())
            except Exception:
                self.count('ui_errors')
        try:
            self.view.BeginInvoke(Action(run))
        except Exception:
            pass

    def request(self, core, args):
        # Snapshot only non-secret fields on the UI thread before deferring.
        if self.stopped.is_set() or args.Response is not None:
            return
        try:
            uri = str(args.Request.Uri)
            kind = classify(uri, str(args.Request.Method))
            if not kind:
                return
            headers = request_headers(((str(h.Key),str(h.Value)) for h in
                args.Request.Headers.GetEnumerator()), kind)
            if headers is None or not self.slots.acquire(blocking=False):
                return
        except Exception:
            return
        hold = None
        try:
            hold = args.GetDeferral()
            self.pool.submit(self.work, args, hold, uri, kind, headers)
        except Exception:
            self.slots.release()
            if hold is not None:
                hold.Complete()

    def work(self, args, hold, uri, kind, headers):
        result = None
        try:
            from System import Action
            result = fetch(uri, kind, headers, self.port, self.stopped, self.count)
        except Exception:
            self.count('worker_errors')
        finally:
            self.slots.release()

        def finish():
            try:
                if result and not self.stopped.is_set():
                    from System import Array, Byte
                    from System.IO import MemoryStream
                    body, response_headers = result
                    stream = MemoryStream(Array[Byte](body))
                    args.Response = self.core.Environment.CreateWebResourceResponse(
                        stream, 200, 'OK', response_headers)
                    self.count(kind)
                    self.count(kind+'_bytes',len(body))
                elif not self.stopped.is_set():
                    self.count('fallback')
            except Exception:
                self.count('ui_errors')
            finally:
                try: hold.Complete()
                except Exception: pass
        try:
            self.view.BeginInvoke(Action(finish))
        except Exception:
            # A disposed WebView has already discarded its outstanding requests.
            self.count('cancelled')

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
