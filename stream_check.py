"""Explicit --stream-check only. Use a muted, disposable, anonymous WebView2.

The public NASA plasma instrument recording has no music. Only playback position
and aggregate counters leave this module. No account, RPC or media files.
"""
import time

HTML = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<iframe id="sc" width="700" height="240" allow="autoplay"
src="https://w.soundcloud.com/player/?url=https%3A//api.soundcloud.com/tracks/324471360&auto_play=false&show_comments=false&show_related=false&show_teaser=false"></iframe>
<script src="https://w.soundcloud.com/player/api.js"></script>
<script>
const widget=SC.Widget('sc'), events=SC.Widget.Events;
window.statusData={ready:false,pos:0,errors:0};
widget.bind(events.READY,()=>{widget.setVolume(0); statusData.ready=true;});
widget.bind(events.PLAY_PROGRESS,e=>{statusData.pos=e.currentPosition;});
widget.bind(events.FINISH,()=>widget.pause());
widget.bind(events.ERROR,()=>statusData.errors++);
window.startProbe=()=>{widget.setVolume(0);widget.play();return true};
window.jump=()=>{widget.seekTo(85000);return true};
</script></body></html>"""


def install_mute(window):
    def init(view, args):
        if args.IsSuccess:
            view.CoreWebView2.IsMuted = True
    view = window.native.webview
    if view.CoreWebView2 is None:
        view.CoreWebView2InitializationCompleted += init
    else:
        view.CoreWebView2.IsMuted = True


def seek_confirmed(before, current, elapsed):
    """Reject natural playback past 85 s when the widget ignored the seek."""
    return (0 <= elapsed <= 10 and 84000 <= current <= 96000
            and current - before >= 15000)


def probe(window, ready, tray, receiver, verdict, note):
    try:
        from System import Action
        from System.Drawing import Point
        def show():
            view = window.native.webview.CoreWebView2
            view.IsMuted = True
            window.native.Opacity = 0
            window.native.Location = Point(-2800, -1400)
            window.native.Show()
        if not window.events.shown.wait(10) or not ready.wait(32):
            raise TimeoutError()
        window.native.Invoke(Action(show))
        js = window.evaluate_js
        for _ in range(60):
            if js('window.statusData?.ready'):
                break
            time.sleep(.3)
        else:
            raise TimeoutError()
        js('window.startProbe()')
        start = changed = time.monotonic()
        last = 0
        last_mark = 0
        requested = None
        sought = False
        while time.monotonic() - start < 120:
            time.sleep(.75)
            status = js('window.statusData') or {}
            now = time.monotonic()
            pos = int(status.get('pos') or 0)
            if pos > last:
                changed = now
                last = pos
            if now - changed > 20 or status.get('errors'):
                raise TimeoutError()
            if pos // 15000 > last_mark:
                last_mark = pos // 15000
                note('Позиция тестовой записи ' + str(pos // 1000) + ' с.')
            if pos >= 63000 and requested is None:
                js('window.jump()')
                requested = (pos, now)
                note('Перемотка к 85 с.')
            elif requested is not None and not sought:
                before, at = requested
                if seek_confirmed(before, pos, now - at):
                    sought = True
                    note('Перемотка подтверждена на ' + str(pos // 1000) + ' с.')
                elif now - at > 10:
                    note('Перемотка не подтверждена.')
                    return
            if sought and pos >= 115000:
                good = receiver is not None and receiver.attached and receiver.stats['media'] >= 4
                verdict.append(good)
                note('Конечная позиция ' + str(pos // 1000) + ' с.')
                note('Поток и перемотка проверены.' if good else 'Тест не подтвердил загрузку фрагментов.')
                return
        raise TimeoutError()
    except Exception as exc:
        note('Проверка потока остановлена. ' + type(exc).__name__)
    finally:
        tray._close()
