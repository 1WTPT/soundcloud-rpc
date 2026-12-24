"""Windows entry point. Remote pages receive no Python API or localhost endpoint."""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import threading
import time
import tempfile
import tkinter as tk
from tkinter import messagebox, simpledialog

from adblock import AdBlock
from presence import PresenceController, track_from_snapshot
from tray import WindowsTray
from recovery import PageReader, wait_for_parent
from delivery import Delivery

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
DATA = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'SoundCloudRPC'
HOME = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).parent
DIRECT = int(os.environ.get('SC_DIRECT_PORT', '0'))
HOSTED = os.getenv('SC_HOSTED') == '1' and getattr(sys, 'frozen', False)
MODE = sys.argv[1] if len(sys.argv) == 2 else ''
DIAG = MODE in ('--network-check', '--system-check', '--ui-check', '--ui-close', '--stream-check')
REPORT = Path(os.getenv('SC_NETWORK_REPORT', str(DATA / 'network.log')))


def request_action(action):
    if not HOSTED or action not in ('restart', 'network'):
        raise ValueError('Unknown launcher action')
    with (HOME / 'action.txt').open('x', encoding='ascii') as f:
        f.write(action)


def network_note(text):
    try:
        with REPORT.open('a', encoding='utf-8') as log:
            log.write(time.strftime('%d.%m %H:%M:%S   ') + text + '\n')
    except OSError:
        pass


def check_page(window, ready, tray, receiver, verdict):
    """Run only on a temporary profile. No RPC, account or playback."""
    started = time.monotonic()
    try:
        if not ready.wait(45):
            raise TimeoutError()
        while time.monotonic()-started < 50:
            if MODE.startswith('--ui-'):
                if getattr(tray, 'network_button', None) is not None and tray.icon is not None:
                    verdict.append(True)
                    network_note('Проверка панели и трея прошла.')
                    break
                time.sleep(.15)
                continue
            status = window.evaluate_js("""(() => ({
              country: window.__sc_hydration?.find(x=>x.hydratable==='geoip')?.data?.country_code,
              controls: !!document.querySelector('.playControls'),
              loaded: document.readyState === 'complete'
            }))()""") or {}
            if status.get('controls') and status.get('loaded'):
                country = status.get('country')
                good = not DIRECT or (receiver.attached and receiver.stats.get('static', 0) > 0)
                region = country if isinstance(country, str) and len(country) == 2 and country.isalpha() else '—'
                verdict.append(good)
                network_note('Проверка окна и плеера — ' + ('успешно' if good else 'неполная') +
                             ', регион ' + region + '.')
                break
            time.sleep(.4)
        else:
            raise TimeoutError()
    except Exception:
        network_note('Не удалось подтвердить загрузку плеера.')
    finally:
        if MODE == '--ui-check' and verdict == [True]:
            tray._restart()
        else:
            tray._close()


def write_stats(receiver):
    if receiver is None:
        return
    with receiver.lock:
        s = receiver.stats.copy()
    network_note(f"Файлы сайта {s['static']}, ответы аудиосервера {s['media']}, "
                 f"повторы {s['retry']}, докачки {s['resumed']}, перезагрузка стартовой страницы {s['startup_retry']}, "
                 f"возврат к загрузке браузером {s['fallback']}, "
                 f"ошибки обработчика {s['worker_errors'] + s['ui_errors']}.")


def client_id() -> str | None:
    """A maintainer's bundled ID takes priority over first-run local setup."""
    for path in (ROOT / 'app_config.json', DATA / 'config.json'):
        try:
            value = str(json.loads(path.read_text(encoding='utf-8'))['client_id']).strip()
            if value.isascii() and value.isdigit() and 17 <= len(value) <= 22:
                return value
        except (OSError, ValueError, KeyError, TypeError):
            pass
    root = tk.Tk()
    root.withdraw()
    try:
        while True:
            value = simpledialog.askstring(
                'SoundCloud RPC — настройка',
                'Введите Application ID из Discord Developer Portal.\n'
                'Это публичный ID приложения, не токен.\n'
                'Автор сборки может указать его заранее в app_config.json.',
                parent=root,
            )
            if value is None:
                return None
            value = value.strip()
            if value.isascii() and value.isdigit() and 17 <= len(value) <= 22:
                (DATA / 'config.json').write_text(
                    json.dumps({'client_id': value}), encoding='utf-8')
                return value
            messagebox.showerror('Application ID', 'Нужен числовой Application ID.', parent=root)
    finally:
        root.destroy()


def run():
    global DATA
    if getattr(sys, 'frozen', False) and not HOSTED:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo('SoundCloud RPC', 'Откройте SoundCloudRPC.exe.', parent=root)
        root.destroy()
        return 2
    temporary = None
    if DIAG:
        temporary = tempfile.TemporaryDirectory(prefix='SoundCloudCheck-', ignore_cleanup_errors=True)
        DATA = Path(temporary.name)
    if sys.platform == 'win32':
        # A stable taskbar identity and an explicit multi-resolution window icon.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('1WTPT.SoundCloudRPC')
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        handlers=[RotatingFileHandler(DATA / 'app.log', maxBytes=500_000,
                                      backupCount=2, encoding='utf-8')],
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )
    app_id = client_id()
    if not app_id:
        return

    import webview
    from pypresence import Presence
    from pypresence.types import ActivityType

    script = (ROOT / 'reader.js').read_text(encoding='utf-8')
    stop = threading.Event()
    ready = threading.Event()
    verdict = []
    html = '<!doctype html><title>UI check</title>' if MODE.startswith('--ui-') else None
    if MODE == '--stream-check':
        from stream_check import HTML
        html = HTML
    label = 'Без VPN' if DIRECT else 'Обычная'
    window = webview.create_window(
        'SoundCloud RPC · ' + label, None if html else 'https://soundcloud.com/discover', html=html,
        width=1180, height=800, min_size=(800, 600),
        hidden=DIAG,
    )
    adblock = AdBlock(DATA / 'adblock.txt')
    receiver = Delivery(DIRECT, stop) if 1024 <= DIRECT <= 65535 else None
    window.events.before_show += adblock.install
    if receiver:
        window.events.before_show += receiver.install
    if MODE == '--stream-check':
        from stream_check import install_mute
        window.events.before_show += install_mute
    window.events.loaded += lambda: ready.set()
    window.events.closed += lambda: stop.set()

    page_reader = PageReader(lambda: window.evaluate_js(script))
    def worker():
        if MODE == '--stream-check':
            from stream_check import probe
            probe(window, ready, tray, receiver, verdict, network_note)
            return
        if DIAG:
            check_page(window, ready, tray, receiver, verdict)
            return
        controller = PresenceController(lambda: Presence(
            app_id, connection_timeout=5, response_timeout=5),
            activity_type=ActivityType.LISTENING)
        title = ''
        page_failed = False
        report_at = time.monotonic()+20
        try:
            while not stop.is_set():
                if time.monotonic() >= report_at:
                    write_stats(receiver)
                    report_at = time.monotonic()+90
                track = None
                if ready.is_set():
                    try:
                        track = track_from_snapshot(page_reader.read())
                        page_failed = False
                    except Exception as exc:
                        if not page_failed:
                            logging.getLogger(__name__).warning('Page read failed: %s', exc)
                        page_failed = True
                controller.tick(track)
                new_title = 'SoundCloud RPC · ' + ('страница не отвечает — Reload / Restart'
                    if page_failed else controller.status)
                if new_title != title and not stop.is_set():
                    try:
                        window.set_title(new_title)
                        title = new_title
                    except Exception:
                        pass
                stop.wait(2)
        finally:
            controller.close()

    thread = threading.Thread(target=worker, name='discord-rpc', daemon=True)
    tray = WindowsTray(window, stop, thread, ROOT / 'assets' / 'app.ico',
                       adblock=adblock, network=label, request=request_action if HOSTED else None)
    window.events.shown += tray.install
    try:
        # WebView2 profile stays in AppData, including SoundCloud login cookies.
        webview.settings['ALLOW_FILE_URLS'] = False
        webview.start(thread.start, gui='edgechromium', private_mode=False,
                      icon=str(ROOT / 'assets' / 'app.ico'),
                      storage_path=str(DATA / 'browser'))
    finally:
        stop.set()
        if thread.ident:
            thread.join(timeout=1.5)
        if receiver:
            receiver.close()
        write_stats(receiver)
        if temporary:
            logging.shutdown()
            # Allow the browser process to release the disposable profile.
            for _ in range(5):
                time.sleep(.4)
                temporary.cleanup()
                if not DATA.exists():
                    break
    return 0 if not DIAG or verdict == [True] else 3


if __name__ == '__main__':
    try:
        wait_for_parent()
        sys.exit(run())
    except Exception:
        logging.exception('Application failed')
        if DIAG:
            network_note('Ошибка инициализации тестовой сборки.')
            sys.exit(4)
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            'SoundCloud RPC',
            'Не удалось запустить приложение.\n'
            'Проверьте Microsoft Edge WebView2 Runtime.\n'
            f'Подробности: {DATA / "app.log"}', parent=root,
        )
        root.destroy()
        raise
