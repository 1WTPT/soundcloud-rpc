import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adblock import AdBlock, is_ad_request


class Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self, sender, args):
        for handler in self.handlers:
            handler(sender, args)


class AdBlockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'adblock.txt'
        self.blocker = AdBlock(self.path)
        patcher = patch('adblock.add_worker_filters')
        self.addCleanup(patcher.stop)
        self.add_workers = patcher.start()
        self.response = Mock(return_value='empty')
        self.core = SimpleNamespace(
            Source='https://soundcloud.com/discover',
            Environment=SimpleNamespace(CreateWebResourceResponse=self.response),
            WebResourceRequested=Event(),
        )
        self.view = SimpleNamespace(CoreWebView2=self.core,
                                    CoreWebView2InitializationCompleted=Event())
        self.window = SimpleNamespace(native=SimpleNamespace(webview=self.view))

    def request(self, uri='https://api-v2.soundcloud.com/audio-ads?track_id=42'):
        args = SimpleNamespace(Request=SimpleNamespace(Uri=uri), Response=None)
        self.core.WebResourceRequested.fire(self.core, args)
        return args.Response

    def test_exact_ad_hosts_and_api_routes(self):
        for url in (
            'https://ads.soundcloud.com/request', 'https://promoted.soundcloud.com/',
            'https://soundcloud-pax.pandora.com/ad',
            'https://api-v2.soundcloud.com/audio-ads?track_id=123',
            'https://api.soundcloud.com/promoted/tracks',
            'https://securepubads.g.doubleclick.net/gampad/ads',
        ):
            with self.subTest(url=url):
                self.assertTrue(is_ad_request(url))

    def test_playback_art_auth_search_and_similar_names_pass(self):
        for url in (
            'https://api-v2.soundcloud.com/tracks/42',
            'https://api-v2.soundcloud.com/media/soundcloud:tracks:42/id/stream/hls',
            'https://cf-hls-media.sndcdn.com/audio/ads.mp3',
            'https://i1.sndcdn.com/artworks-foo-t500x500.jpg',
            'https://api-v2.soundcloud.com/search?q=audio-ads',
            'https://soundcloud.com/audio-ads/song', 'https://api-auth.soundcloud.com/sign-in',
            'https://soundcloud.com/tags.js', 'https://api-v2.soundcloud.com/audio-ads-mix',
            'https://ads.soundcloud.com.example.org/', 'https://ads.soundcloud.com@example.org/',
            'https://example.org/?url=https://ads.soundcloud.com/', 'blob:https://soundcloud.com/id',
            'https://[broken', '',
        ):
            with self.subTest(url=url):
                self.assertFalse(is_ad_request(url))

    def test_ready_before_navigation_and_no_duplicate_subscription(self):
        self.view.CoreWebView2 = None
        self.blocker.install(self.window)
        self.assertFalse(self.blocker.available)
        self.view.CoreWebView2 = self.core
        self.view.CoreWebView2InitializationCompleted.fire(self.view, SimpleNamespace(IsSuccess=True))
        self.blocker.install(self.window)
        self.assertTrue(self.blocker.available)
        self.add_workers.assert_called_once_with(self.core)
        self.assertEqual(self.request(), 'empty')
        self.response.assert_called_once_with(None, 204, 'No Content', 'Cache-Control: no-store')

    def test_older_runtime_keeps_document_filter(self):
        self.add_workers.side_effect = NotImplementedError()
        self.blocker.install(self.window)
        self.assertEqual(self.request(), 'empty')

    def test_scope_is_soundcloud_only(self):
        self.blocker.install(self.window)
        for self.core.Source in ('https://accounts.google.com/', 'https://soundcloud.com.evil/',
                                 'http://soundcloud.com/', 'about:blank'):
            self.assertIsNone(self.request())
        self.core.Source = 'https://www.soundcloud.com/song'
        self.assertEqual(self.request(), 'empty')

    def test_toggle_takes_effect_immediately_and_survives_restart(self):
        self.blocker.install(self.window)
        self.assertEqual(self.request(), 'empty')
        self.blocker.toggle()
        self.assertIsNone(self.request())
        self.assertFalse(AdBlock(self.path).enabled)
        self.blocker.toggle()
        self.assertTrue(AdBlock(self.path).enabled)
        self.assertEqual(self.request(), 'empty')

    def test_setting_write_error_does_not_break_toggle(self):
        self.blocker.install(self.window)
        self.path.mkdir()
        with self.assertLogs('adblock', level='WARNING'):
            self.blocker.toggle()
        self.assertIsNone(self.request())

    def test_webview_errors_leave_site_usable_and_do_not_log_urls(self):
        self.blocker.install(self.window)
        self.response.side_effect = RuntimeError('private request')
        with self.assertLogs('adblock', level='WARNING') as logs:
            self.assertIsNone(self.request('https://ads.soundcloud.com/?private'))
        self.assertNotIn('private', str(logs.output))
        self.assertFalse(self.blocker.available)
        self.assertIsNone(self.request())
        self.response.assert_called_once()
