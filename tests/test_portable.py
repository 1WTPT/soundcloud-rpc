"""Non-network checks for the single-exe build and launcher requests."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import threading
import unittest

import app
from scripts import package
from stream_check import seek_confirmed
from tray import WindowsTray


class PortableTests(unittest.TestCase):
    def test_stream_diagnostic_requires_a_real_seek(self):
        self.assertTrue(seek_confirmed(63500, 85270, 1.5))
        self.assertFalse(seek_confirmed(63500, 85000, 21.5))
        self.assertFalse(seek_confirmed(63500, 64000, .5))
        self.assertFalse(seek_confirmed(63500, 115000, 2))
        self.assertFalse(seek_confirmed(82000, 85000, 3))

    def test_network_action_does_not_launch_a_child_by_itself(self):
        stop = threading.Event()
        actions = []
        tray = WindowsTray(None, stop, SimpleNamespace(ident=None), 'unused',
                           network='Обычная', request=actions.append)
        tray._ui = lambda f: f()
        tray.form = SimpleNamespace(Close=lambda: actions.append('closed'))
        with patch('tray.threading.Timer'), patch('tray.threading.Thread') as thread:
            tray._network()
            self.assertTrue(stop.is_set())
            thread.return_value.start.assert_called_once()
            tray._finish()
            tray._network()
            self.assertFalse(tray.restart_requested)
            self.assertEqual(actions, ['network', 'closed'])

    def test_hosted_restart_returns_to_launcher(self):
        calls = []
        tray = WindowsTray(None, threading.Event(), SimpleNamespace(ident=None), 'unused',
                           network='Без VPN', request=calls.append)
        tray._ui = lambda f: f()
        tray.form = SimpleNamespace(Close=lambda: calls.append('closed'))
        with patch('tray.threading.Timer'), patch('tray.threading.Thread'), patch('recovery.launch_restart') as child:
            tray._restart()
            tray._finish()
            child.assert_not_called()
        self.assertEqual(calls, ['restart', 'closed'])

    def test_action_is_exclusive_and_allowlisted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, 'HOME', Path(tmp)), patch.object(app, 'HOSTED', True):
            with self.assertRaises(ValueError):
                app.request_action('arbitrary')
            app.request_action('network')
            self.assertEqual((Path(tmp) / 'action.txt').read_bytes(), b'network')
            with self.assertRaises(FileExistsError):
                app.request_action('restart')

    def test_source_run_does_not_write_actions(self):
        with patch.object(app, 'HOSTED', False):
            with self.assertRaises(ValueError):
                app.request_action('restart')

    def test_package_lock_and_contents(self):
        self.assertEqual(set(package.DIRECT) | set(package.LOCK['libraries']),
                         {'winws2.exe', 'cygwin1.dll', 'WinDivert.dll', 'WinDivert64.sys',
                          'zapret-lib.lua', 'zapret-antidpi.lua', 'tls-google3.bin'})
        for group in ('source', 'downloads'):
            for name, (url, sha) in package.LOCK[group].items():
                self.assertTrue(url.startswith('https://'))
                self.assertEqual(name, Path(name).name)
                self.assertRegex(sha, r'^[0-9A-F]{64}$')

    def test_reject_modified_cached_download(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(package, 'CACHE', Path(tmp)):
            (Path(tmp) / 'winws2.exe').write_bytes(b'wrong file')
            with patch('urllib.request.urlopen') as download:
                with self.assertRaises(ValueError):
                    package.dependency('winws2.exe')
                download.assert_not_called()

    def test_system_mode_skips_counters(self):
        with patch.object(app, 'network_note') as note:
            app.write_stats(None)
            note.assert_not_called()


if __name__ == '__main__':
    unittest.main()
