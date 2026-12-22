"""Local, switchable filtering for SoundCloud's WebView2 window."""
import logging
from pathlib import Path
from urllib.parse import urlsplit


log = logging.getLogger(__name__)
_SITES = ('https://soundcloud.com/', 'https://www.soundcloud.com/')
_AD_HOSTS = frozenset({
    'ads.soundcloud.com', 'promoted.soundcloud.com',
    'soundcloud-pax.pandora.com', 'soundcloud.pandora.com',
    'soundcloud.deliveryengine.adswizz.com', 'delivery.adswizz.com',
    'securepubads.g.doubleclick.net', 'googleads.g.doubleclick.net',
    'pubads.g.doubleclick.net', 'pagead2.googlesyndication.com',
})
_API_HOSTS = frozenset({'api.soundcloud.com', 'api-v2.soundcloud.com'})
_AD_ROUTES = frozenset({'audio-ad', 'audio-ads', 'promoted', 'ads'})


def add_worker_filters(core):
    # pywebview's two-argument filter covers the page but misses service workers.
    # Keep the optional worker callbacks limited to potential ad URLs.
    from Microsoft.Web.WebView2.Core import (
        CoreWebView2WebResourceContext as Context,
        CoreWebView2WebResourceRequestSourceKinds as Sources,
    )
    workers = Sources.ServiceWorker | Sources.SharedWorker
    for host in _AD_HOSTS:
        core.AddWebResourceRequestedFilter(f'https://{host}/*', Context.All, workers)
    for host in _API_HOSTS:
        for route in _AD_ROUTES:
            core.AddWebResourceRequestedFilter(f'https://{host}/{route}*', Context.All, workers)


def is_ad_request(uri: str) -> bool:
    # Ignore query parameters (including search terms and signed media URLs).
    if not uri.startswith('https://'):
        return False
    try:
        url = urlsplit(uri.partition('?')[0])
    except ValueError:
        return False
    if url.netloc in _AD_HOSTS:
        return True
    return (url.netloc in _API_HOSTS and
            url.path.removeprefix('/').partition('/')[0] in _AD_ROUTES)


class AdBlock:
    def __init__(self, path: Path):
        self.path = path
        self.enabled = True
        self.available = False
        self.on_change = None
        try:
            self.enabled = path.read_text(encoding='ascii').strip() != 'off'
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError):
            log.warning('Could not read AdBlock preference')

    def toggle(self):
        if not self.available:
            return
        self.enabled = not self.enabled
        try:
            self.path.write_text('on' if self.enabled else 'off', encoding='ascii')
        except OSError:
            log.warning('AdBlock change applies only to this session')
        self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()

    def install(self, window):
        # before_show runs on the WinForms thread, before the first navigation.
        view = window.native.webview
        if view.CoreWebView2 is None:
            view.CoreWebView2InitializationCompleted += self._ready
        else:
            self._attach(view.CoreWebView2)

    def _ready(self, view, args):
        if args.IsSuccess:
            self._attach(view.CoreWebView2)

    def _attach(self, core):
        # pywebview 6.2.1 already registers '*' for document requests.
        if self.available:
            return
        try:
            core.WebResourceRequested += self._request
            self.available = True
        except Exception:
            log.warning('WebView2 request filtering unavailable')
            return
        try:
            add_worker_filters(core)
        except Exception:
            log.info('Worker filtering unavailable, using page filters only')
        self._changed()

    def _request(self, core, args):
        if not self.available or not self.enabled:
            return
        try:
            if is_ad_request(args.Request.Uri) and (core.Source or '').startswith(_SITES):
                args.Response = core.Environment.CreateWebResourceResponse(
                    None, 204, 'No Content', 'Cache-Control: no-store')
        except Exception:
            # Fail open and don't include request URLs or headers in the log.
            self.available = False
            log.warning('AdBlock stopped after a WebView2 error')
            self._changed()
