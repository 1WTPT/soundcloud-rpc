"""Independent STA message loop keeps the tray usable when the browser hangs."""
import logging
import os
import threading
from pathlib import Path


def finish_shutdown(stop, worker, destroy, timeout=1.5):
    stop.set()
    if worker.ident:
        worker.join(timeout=timeout)
    destroy()


class WindowsTray:
    def __init__(self, window, stop, worker, icon_path, force_exit=os._exit, *,
                 adblock=None, network=None, request=None):
        self.window, self.stop, self.worker = window, stop, worker
        self.adblock = adblock
        self.network, self.request = network, request
        self.requested_action = None
        self.icon_path = str(icon_path)
        self.force_exit = force_exit
        self.exiting = threading.Event()
        self.install_lock = threading.Lock()
        self.installed = False
        self.icon = None
        self.restart_requested = False

    def install(self):
        with self.install_lock:
            if self.installed:
                return
            self.installed = True
        from System import Action
        from System.Threading import Thread, ThreadStart, ApartmentState
        self.form = self.window.native
        self.native_thread = Thread(ThreadStart(self._run_tray))
        self.native_thread.SetApartmentState(ApartmentState.STA)
        self.native_thread.IsBackground = True
        self.native_thread.Start()
        self.form.BeginInvoke(Action(self._install_toolbar))

    def _run_tray(self):
        from System.Drawing import Icon
        from System.Windows.Forms import Application, ApplicationContext, ContextMenuStrip, NotifyIcon, Control
        self.context = ApplicationContext()
        self.dispatcher = Control()
        _ = self.dispatcher.Handle
        try:
            self.image = Icon(self.icon_path)
            self.menu = ContextMenuStrip()
            actions = [('Open', self._open), ('Reload', self._reload), ('Restart', self._restart)]
            if self.request:
                actions.append(('Сеть', self._network))
            for label, handler in actions + [('Close', self._close)]:
                item = self.menu.Items.Add(label)
                item.Click += handler
                setattr(self, label.lower() + '_item', item)
            self.icon = NotifyIcon()
            self.icon.Icon = self.image
            self.icon.Text = 'SoundCloud RPC'
            self.icon.ContextMenuStrip = self.menu
            self.icon.DoubleClick += self._open
            self.icon.Visible = True
            Application.Run(self.context)
        except Exception:
            logging.getLogger(__name__).exception('Tray failed')
        finally:
            if self.icon is not None:
                self.icon.Visible = False
                self.icon.Dispose()
                self.icon = None
            if hasattr(self,'menu'): self.menu.Dispose()
            if hasattr(self,'image'): self.image.Dispose()
            self.dispatcher.Dispose()

    def _install_toolbar(self):
        from System.Drawing import Color, Font
        from System.Windows.Forms import (ToolStrip, ToolStripButton, DockStyle,
            ToolStripItemDisplayStyle, ToolStripGripStyle, ToolStripProfessionalRenderer, Padding)
        self.form.FormClosing += self._on_closing
        self.form.FormClosed += self._on_closed
        self.toolbar = ToolStrip()
        self.toolbar.Dock = DockStyle.Top
        self.toolbar.GripStyle = ToolStripGripStyle.Hidden
        self.toolbar.AutoSize = False
        self.toolbar.Height = 30
        self.toolbar.Padding = Padding(8, 2, 8, 2)
        self.toolbar.BackColor = Color.FromArgb(23, 23, 23)
        self.toolbar.ForeColor = Color.FromArgb(184, 184, 184)
        try:
            import ctypes
            from System import IntPtr
            from System.Drawing.Text import PrivateFontCollection
            path = Path(self.icon_path).parent / 'fonts' / 'Nunito-Regular.ttf'
            # GDI may reject a path inside the unpacked EXE. Keep one private
            # in-memory copy alive for the GDI+ collection and ToolStrip (GDI).
            data = path.read_bytes()
            self.font_buffer = ctypes.create_string_buffer(data)
            add_font = ctypes.windll.gdi32.AddFontMemResourceEx
            add_font.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_uint)]
            add_font.restype = ctypes.c_void_p
            count = ctypes.c_uint()
            if not add_font(self.font_buffer, len(data), None, ctypes.byref(count)):
                raise OSError('Could not load bundled Nunito font')
            self.toolbar_fonts = PrivateFontCollection()
            self.toolbar_fonts.AddMemoryFont(IntPtr(ctypes.addressof(self.font_buffer)), len(data))
            self.toolbar.Font = Font(self.toolbar_fonts.Families[0], 10)
        except Exception:
            logging.getLogger(__name__).exception('Toolbar font unavailable')
            self.toolbar.Font = Font('Segoe UI', 10)
        self.toolbar_renderer = ToolStripProfessionalRenderer()
        self.toolbar_renderer.RoundedEdges = False
        self.toolbar_renderer.RenderToolStripBackground += self._paint_toolbar_background
        self.toolbar_renderer.RenderToolStripBorder += self._paint_toolbar_border
        self.toolbar_renderer.RenderButtonBackground += self._paint_toolbar_button
        self.toolbar.Renderer = self.toolbar_renderer
        self.back_button = self._arrow_button('Назад', '←', self._back)
        self.forward_button = self._arrow_button('Вперёд', '→', self._forward)
        self.forward_button.Margin = Padding(0, 0, 10, 0)
        actions = [('Reload', self._reload), ('Restart', self._restart)]
        if self.request:
            actions.append(('Сеть', self._network))
        if self.adblock is not None:
            actions.append(('AdBlock', self._toggle_adblock))
        for label, handler in actions:
            button = ToolStripButton(label)
            button.DisplayStyle = ToolStripItemDisplayStyle.Text
            button.ForeColor = self.toolbar.ForeColor
            button.Padding = Padding(8, 0, 8, 0)
            button.Margin = Padding(0, 0, 4, 0)
            button.Click += handler
            self.toolbar.Items.Add(button)
            if label == 'Сеть':
                self.network_button = button
                button.Text = 'Сеть · ' + self.network
                button.ToolTipText = 'Сменить режим сети. Плеер перезапустится, воспроизведение остановится.'
                if self.network == 'Без VPN':
                    button.ForeColor = Color.FromArgb(255, 125, 65)
            if label == 'AdBlock':
                from System.Windows.Forms import ToolStripItemAlignment
                button.Alignment = ToolStripItemAlignment.Right
                self.adblock_button = button
                self.adblock.on_change = self._update_adblock
                self._update_adblock()
        self.form.Controls.Add(self.toolbar)
        self.toolbar.SendToBack()
        view = getattr(self.form, 'webview', None)
        if view is not None:
            if view.CoreWebView2 is None:
                view.CoreWebView2InitializationCompleted += self._history_ready
            else:
                self._bind_history(view.CoreWebView2)

    def _arrow_button(self, label, arrow, handler):
        from System.Windows.Forms import ToolStripButton, ToolStripItemDisplayStyle, Padding
        button = ToolStripButton(arrow)
        button.DisplayStyle = getattr(ToolStripItemDisplayStyle, 'None')
        button.AutoSize = False
        button.Width = 32
        button.Margin = Padding(0, 0, 2, 0)
        button.ToolTipText = label
        button.AccessibleName = label
        button.Enabled = False
        button.Click += handler
        button.Paint += self._paint_arrow
        self.toolbar.Items.Add(button)
        return button

    def _paint_arrow(self, button, args):
        from System.Drawing import Color, Pen
        from System.Drawing.Drawing2D import LineCap, SmoothingMode
        graphics = args.Graphics
        old_mode = graphics.SmoothingMode
        color = self.toolbar.ForeColor if button.Enabled else Color.FromArgb(86, 86, 86)
        pen = Pen(color, 1.7)
        try:
            pen.StartCap = pen.EndCap = LineCap.Round
            graphics.SmoothingMode = SmoothingMode.AntiAlias
            x, y = button.Width // 2, button.Height // 2
            direction = -1 if button.Text == '←' else 1
            graphics.DrawLine(pen, x - 7, y, x + 7, y)
            for offset in (-6, 6):
                graphics.DrawLine(pen, x + direction * 7, y, x + direction, y + offset)
        finally:
            graphics.SmoothingMode = old_mode
            pen.Dispose()

    def _history_ready(self, view, args):
        if args.IsSuccess:
            self._bind_history(view.CoreWebView2)

    def _bind_history(self, core):
        # HistoryChanged also covers in-page pushState/popstate navigation.
        core.HistoryChanged += self._update_history
        self._update_history(core)

    def _update_history(self, core, *_):
        if not self.exiting.is_set():
            self.back_button.Enabled = core.CanGoBack
            self.forward_button.Enabled = core.CanGoForward

    def _back(self, *_):
        self._navigate(forward=False)

    def _forward(self, *_):
        self._navigate(forward=True)

    def _navigate(self, *, forward):
        if self.exiting.is_set():
            return
        try:
            core = self.form.webview.CoreWebView2
            if forward and core.CanGoForward:
                core.GoForward()
            elif not forward and core.CanGoBack:
                core.GoBack()
        except Exception:
            logging.getLogger(__name__).warning('History navigation unavailable')

    def _update_adblock(self):
        from System.Drawing import Color
        button = self.adblock_button
        button.Enabled = self.adblock.available
        active = self.adblock.available and self.adblock.enabled
        button.ForeColor = Color.FromArgb(255, 119, 51) if active else self.toolbar.ForeColor
        if self.adblock.available:
            button.Text = 'AdBlock ON' if active else 'AdBlock OFF'
            button.ToolTipText = ('Фильтр рекламы SoundCloud. Переключение действует '
                                  'на новые запросы. Для обновления страницы нажми Reload.')
        else:
            button.Text = 'AdBlock —'
            button.ToolTipText = 'Фильтр WebView2 пока недоступен'

    def _toggle_adblock(self, *_):
        if not self.exiting.is_set():
            self.adblock.toggle()

    def _paint_toolbar_background(self, sender, args):
        from System.Drawing import SolidBrush
        brush = SolidBrush(self.toolbar.BackColor)
        try:
            args.Graphics.FillRectangle(brush, self.toolbar.ClientRectangle)
        finally:
            brush.Dispose()

    def _paint_toolbar_border(self, sender, args):
        from System.Drawing import Color, Pen
        pen = Pen(Color.FromArgb(38, 38, 38))
        try:
            args.Graphics.DrawLine(pen, 0, self.toolbar.Height - 1,
                                   self.toolbar.Width, self.toolbar.Height - 1)
        finally:
            pen.Dispose()

    def _paint_toolbar_button(self, sender, args):
        from System.Drawing import Color, SolidBrush, Rectangle
        item = args.Item
        shade = 55 if item.Pressed else 39 if item.Selected else 23
        brush = SolidBrush(Color.FromArgb(shade, shade, shade))
        try:
            args.Graphics.FillRectangle(brush, Rectangle(0, 0, item.Width, item.Height))
        finally:
            brush.Dispose()

    def _ui(self, action):
        from System import Action
        self.form.BeginInvoke(Action(action))

    def _open(self, *_):
        if self.exiting.is_set(): return
        def show():
            from System.Windows.Forms import FormWindowState
            self.form.Show()
            if self.form.WindowState == FormWindowState.Minimized:
                self.form.WindowState = FormWindowState.Normal
            self.form.Activate()
        self._ui(show)

    def _on_closing(self, sender, args):
        # Respect OS shutdown and Task Manager termination.
        reason = str(getattr(args, 'CloseReason', 'UserClosing'))
        if (reason == 'UserClosing' and not self.exiting.is_set()
                and self.icon and self.icon.Visible):
            args.Cancel = True
            self.form.Hide()

    def _reload(self, *_):
        if self.exiting.is_set(): return
        def reload_page():
            try:
                self.form.browser.webview.CoreWebView2.Reload()
            except Exception:
                logging.getLogger(__name__).exception('Reload failed; use Restart')
        self._ui(reload_page)

    def _restart(self, *_):
        if not self.exiting.is_set():
            self.restart_requested = True
            self.requested_action = 'restart'
            self._close()

    def _network(self, *_):
        if self.request and not self.exiting.is_set():
            self.requested_action = 'network'
            self._close()

    def _close(self, *_):
        with self.install_lock:
            if self.exiting.is_set(): return
            self.exiting.set()
        self.stop.set()
        threading.Thread(target=self._finish, name='app-shutdown', daemon=True).start()

    def _finish(self):
        if self.requested_action and self.request:
            try:
                self.request(self.requested_action)
            except OSError:
                logging.getLogger(__name__).exception('Launcher request failed')
        elif self.restart_requested:
            from recovery import launch_restart
            launch_restart()
        # Only this app's PID is terminated if clean shutdown cannot finish.
        watchdog = threading.Timer(3, lambda: self.force_exit(0))
        watchdog.daemon = True
        watchdog.start()
        try:
            self._ui(self.form.Close)
        except Exception:
            logging.getLogger(__name__).exception('Window close request failed')
        finish_shutdown(self.stop, self.worker, lambda: None)

    def _on_closed(self, *_):
        self.exiting.set()
        self.stop.set()
        if self.adblock is not None:
            self.adblock.on_change = None
        if hasattr(self, 'dispatcher') and not self.dispatcher.IsDisposed:
            from System import Action
            self.dispatcher.BeginInvoke(Action(self.context.ExitThread))
