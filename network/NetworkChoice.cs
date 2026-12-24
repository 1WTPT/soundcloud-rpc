using System;
using System.Drawing;
using System.Windows.Forms;

namespace SoundCloudDirect
{
    // No connection is made until the user has selected the route.
    internal sealed class NetworkChoice : Form
    {
        static readonly Color Accent = Color.FromArgb(255, 85, 0);
        static readonly Color PanelColor = Color.FromArgb(38, 38, 40);
        static readonly Color Secondary = Color.FromArgb(201, 201, 207);

        internal NetworkChoice(bool external)
        {
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96, 96);
            Font = new Font("Segoe UI", 10);
            BackColor = Color.FromArgb(22, 22, 24);
            ForeColor = Color.White;
            Text = "SoundCloud RPC";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            ClientSize = new Size(492, 390);
            LabelAt("SoundCloud RPC", 24, 18, 439, 35, 19, FontStyle.Bold, Color.White);
            LabelAt("Как подключаться к SoundCloud?", 25, 57, 445, 26, 11, FontStyle.Regular, Secondary);
            var direct = Choice(external ? "Без VPN  ·  запущенный zapret" : "Без VPN  ·  встроенный zapret",
                                98, true, DialogResult.Yes);
            LabelAt(external ? "Используем уже работающий фильтр. Его настройки и списки останутся прежними."
                             : "Windows запросит разрешение на запуск WinDivert. Фильтр действует до выхода через Close.",
                    26, 152, 442, 45, 10, FontStyle.Regular, Secondary);
            Choice("Обычная сеть", 207, false, DialogResult.No);
            LabelAt("С текущими настройками Windows. Подходит, если сайт и треки уже работают.",
                    26, 260, 440, 45, 10, FontStyle.Regular, Secondary);
            LabelAt("В режиме «Без VPN» SoundCloud видит IP провайдера. Запросы имён идут в Google DNS. Сменить режим можно кнопкой «Сеть».",
                    26, 321, 440, 63, 9, FontStyle.Regular, Color.FromArgb(172, 172, 182));
            AcceptButton = direct;
            KeyPreview = true;
            KeyDown += (sender, e) => { if (e.KeyCode == Keys.Escape) Close(); };
        }

        void LabelAt(string content, int x, int y, int width, int height, float size, FontStyle style, Color color)
        {
            Controls.Add(new Label {
                Text = content, Bounds = new Rectangle(x, y, width, height), ForeColor = color,
                Font = new Font("Segoe UI", size, style), AutoEllipsis = true
            });
        }

        Button Choice(string name, int top, bool primary, DialogResult result)
        {
            var b = new Button {
                Text = name, DialogResult = result, FlatStyle = FlatStyle.Flat,
                Bounds = new Rectangle(26, top, 440, 45), TextAlign = ContentAlignment.MiddleLeft,
                Padding = new Padding(12, 0, 0, 0), Cursor = Cursors.Hand,
                Font = new Font("Segoe UI", 11, FontStyle.Bold),
                BackColor = primary ? Accent : PanelColor,
                ForeColor = primary ? Color.FromArgb(20, 20, 20) : Color.White,
                AccessibleName = name, UseVisualStyleBackColor = false
            };
            b.FlatAppearance.BorderSize = 0;
            b.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(255, 115, 43) : Color.FromArgb(56, 56, 61);
            Controls.Add(b);
            return b;
        }

        internal static bool? Ask()
        {
            using (var form = new NetworkChoice(Filter.Running()))
            {
                var result = form.ShowDialog();
                if (result == DialogResult.Yes) return true;
                if (result == DialogResult.No) return false;
                return null;
            }
        }

        internal static void ShowNotices()
        {
            using (var form = new Form { Text = "SoundCloud RPC  ·  Лицензии", StartPosition = FormStartPosition.CenterScreen,
                Size = new Size(820, 580), MinimumSize = new Size(440, 320), Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) })
            {
                form.Controls.Add(new TextBox {
                    Text = Bundle.ReadNotices().Replace("\r\n","\n").Replace("\n","\r\n"), Multiline = true,
                    ReadOnly = true, Dock = DockStyle.Fill, ScrollBars = ScrollBars.Vertical,
                    BackColor = Color.FromArgb(23,23,23), ForeColor = Color.White,
                    Font = new Font("Consolas", 10), BorderStyle = BorderStyle.None
                });
                form.ShowDialog();
            }
        }
    }
}
