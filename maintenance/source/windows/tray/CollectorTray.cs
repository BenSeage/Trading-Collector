using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace ImdcTray
{
    static class Program
    {
        [STAThread]
        static int Main()
        {
            if (!Environment.UserInteractive) return 3;
            using (var singleton = new TraySingleton())
            {
                if (!singleton.Owned) return 0;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                try
                {
                    var folder = AppDomain.CurrentDomain.BaseDirectory;
                    var words = new Words(folder);
                    using (var app = new TrayContext(words, new CollectorAccess(folder)))
                        Application.Run(app);
                    return 0;
                }
                catch (Exception)
                {
                    MessageBox.Show("系統匣無法啟動，請核對程式與繁體中文翻譯檔。",
                                    "行情收集系統匣", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 2;
                }
            }
        }
    }

    sealed class TraySingleton : IDisposable
    {
        internal const string Name = @"Local\IMDC-Collector-Tray";
        readonly Mutex mutex;
        internal readonly bool Owned;

        internal TraySingleton() : this(Name) { }
        internal TraySingleton(string name)
        {
            mutex = new Mutex(false, name);
            try { Owned = mutex.WaitOne(0); }
            catch (AbandonedMutexException) { Owned = true; }
        }

        public void Dispose()
        {
            if (Owned) mutex.ReleaseMutex();
            mutex.Dispose();
        }
    }

    sealed class TrayContext : ApplicationContext
    {
        readonly Words words;
        readonly CollectorAccess collector;
        readonly NotifyIcon tray = new NotifyIcon();
        readonly ContextMenuStrip menu = new ContextMenuStrip();
        readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 1000 };
        readonly CancellationTokenSource closing = new CancellationTokenSource();
        readonly ToolStripMenuItem startItem, stopItem;
        readonly Icon[] icons;
        Reading current = Reading.Unknown(null, DateTimeOffset.UtcNow);
        bool polling, operating, disposed, dialog;
        long nextApi, nextClosed;

        internal TrayContext(Words words, CollectorAccess collector)
        {
            this.words = words;
            this.collector = collector;
            icons = new[] { DrawIcon(Color.FromArgb(204, 139, 8)), DrawIcon(Color.FromArgb(0, 126, 68)),
                            DrawIcon(Color.FromArgb(197, 43, 55)), DrawIcon(Color.FromArgb(104, 113, 125)) };
            Add("open", (_, __) => OpenDashboard());
            Add("status", (_, __) => ShowStatus());
            menu.Items.Add(new ToolStripSeparator());
            startItem = Add("start", async (_, __) => await Operate(false));
            stopItem = Add("stop", async (_, __) => await Operate(true));
            menu.Items.Add(new ToolStripSeparator());
            Add("exit", (_, __) => ExitThread());
            tray.ContextMenuStrip = menu;
            tray.MouseDoubleClick += (_, e) => { if (e.Button == MouseButtons.Left) OpenDashboard(); };
            Render();
            tray.Visible = true;
            timer.Tick += async (_, __) => await Tick();
            timer.Start();
            // WinForms NotifyIcon handles the shell's TaskbarCreated message and registers its current icon again.
        }

        ToolStripMenuItem Add(string key, EventHandler click)
        {
            var item = new ToolStripMenuItem(words[key]);
            item.Click += click;
            menu.Items.Add(item);
            return item;
        }

        static long After(int seconds)
        {
            return Stopwatch.GetTimestamp() + seconds * Stopwatch.Frequency;
        }

        async Task Tick()
        {
            if (current.Expired(DateTimeOffset.UtcNow))
            {
                current = Reading.Unknown("stale_snapshot", DateTimeOffset.UtcNow);
                Render();
            }
            if (polling || Stopwatch.GetTimestamp() < nextApi) return;
            polling = true;
            try
            {
                var result = await collector.ReadApi(closing.Token);
                if (disposed) return;
                var prior = current;
                current = result;
                if (result.State == "UNKNOWN" && result.Observed == null && prior.Lamp == Lamp.Gray
                    && result.Reason == "status_unavailable" && !prior.Expired(DateTimeOffset.UtcNow))
                    current = prior;
                Render();
                if (result.Reason == "status_unavailable" && Stopwatch.GetTimestamp() >= nextClosed)
                {
                    nextClosed = After(12);
                    var verified = await collector.ReadLocalStatus(words);
                    // Take a new HTTP sample after the CLI returns in case a new run appeared.
                    if (!disposed && verified != null)
                    {
                        var latest = await collector.ReadApi(closing.Token);
                        if (!disposed)
                        {
                            current = latest.Reason == "status_unavailable"
                                ? verified : latest;
                            Render();
                        }
                    }
                }
            }
            catch (Exception)
            {
                if (!disposed)
                {
                    current = Reading.Unknown("status_unavailable", DateTimeOffset.UtcNow);
                    Render();
                }
            }
            finally
            {
                nextApi = After(2);
                polling = false;
            }
        }

        void Render()
        {
            var hint = words["brand"] + " · " + words.State(current.State);
            if (current.Reason == "background_io_paused" || current.Reason == "recovery_budget_exhausted")
                hint += " · " + words.Reason(current.Reason);
            if (operating) hint += " · " + words["operation_busy"];
            var lamp = operating && current.Lamp != Lamp.Red ? Lamp.Yellow : current.Lamp;
            if (tray.Icon != icons[(int)lamp]) tray.Icon = icons[(int)lamp];
            // .NET Framework NotifyIcon limits tooltips to 63 UTF-16 code units.
            tray.Text = hint.Length <= 63 ? hint : hint.Substring(0, 62) + "…";
            startItem.Enabled = stopItem.Enabled = !operating && !dialog;
        }

        async Task Operate(bool stop)
        {
            if (operating || dialog) return;
            if (stop && ShowDialog(words["confirm_stop"], words["confirm"]) != DialogResult.OK) return;
            operating = true;
            Render();
            try
            {
                var result = await collector.Operate(stop);
                if (!disposed)
                    ShowTip(result == 0 ? words[stop ? "stop_done" : "start_done"]
                                       : String.Format(CultureInfo.InvariantCulture, words["action_unconfirmed"], result));
            }
            catch (Exception)
            {
                if (!disposed) ShowTip(words["entry_unavailable"]);
            }
            finally
            {
                operating = false;
                nextClosed = nextApi = 0;
                if (!disposed) Render();
            }
        }

        void OpenDashboard()
        {
            try { Process.Start(new ProcessStartInfo(collector.Dashboard().AbsoluteUri) { UseShellExecute = true }); }
            catch (Exception) { ShowTip(words["open_failed"]); }
        }

        void ShowTip(string text)
        {
            tray.ShowBalloonTip(4000, words["title"], text, ToolTipIcon.Info);
        }

        void ShowStatus()
        {
            if (dialog) return;
            var sample = current;
            var text = words["state_label"] + "：" + words.State(sample.State);
            if (sample.Session != null) text += "\r\n" + words["session_label"] + "：" + words.State(sample.Session);
            if (sample.Reason != null) text += "\r\n" + words["reason_label"] + "：" + words.Reason(sample.Reason);
            if (sample.Observed.HasValue)
                text += "\r\n" + words["observed_label"] + "：" +
                    sample.Observed.Value.ToOffset(TimeSpan.FromHours(8)).ToString("yyyy/MM/dd HH:mm:ss", CultureInfo.InvariantCulture)
                    + "（臺北時間）";
            if (sample.Run != null) text += "\r\n" + words["run_label"] + "：" + sample.Run;
            ShowDialog(text, null);
        }

        DialogResult ShowDialog(string text, string confirm)
        {
            dialog = true;
            Render();
            try
            {
                using (var form = new Form
                {
                    Text = words["title"], StartPosition = FormStartPosition.CenterScreen, ShowInTaskbar = false,
                    TopMost = true, MinimizeBox = false, MaximizeBox = false, FormBorderStyle = FormBorderStyle.FixedDialog,
                    AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                    AutoScaleMode = AutoScaleMode.Dpi, Padding = new Padding(16)
                })
                {
                    var layout = new FlowLayoutPanel
                    {
                        FlowDirection = FlowDirection.TopDown, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                        Dock = DockStyle.Fill, WrapContents = false
                    };
                    var label = new Label { AutoSize = true, MaximumSize = new Size(420, 0), Text = text };
                    var buttons = new FlowLayoutPanel
                    {
                        FlowDirection = FlowDirection.RightToLeft, WrapContents = false, AutoSize = true,
                        Anchor = AnchorStyles.Right, Margin = new Padding(0, 12, 0, 0)
                    };
                    var cancel = new Button { Text = words[confirm == null ? "dismiss" : "cancel"], AutoSize = true, DialogResult = DialogResult.Cancel };
                    buttons.Controls.Add(cancel);
                    if (confirm != null)
                        buttons.Controls.Add(new Button { Text = confirm, AutoSize = true, DialogResult = DialogResult.OK });
                    form.AcceptButton = cancel;
                    form.CancelButton = cancel;
                    layout.Controls.Add(label);
                    layout.Controls.Add(buttons);
                    form.Controls.Add(layout);
                    form.ActiveControl = cancel;
                    return form.ShowDialog();
                }
            }
            finally
            {
                dialog = false;
                if (!disposed) Render();
            }
        }

        static Icon DrawIcon(Color color)
        {
            using (var bitmap = new Bitmap(32, 32))
            {
                using (var graphic = Graphics.FromImage(bitmap))
                using (var brush = new SolidBrush(color))
                using (var stroke = new Pen(Color.White, 3) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round })
                {
                    graphic.SmoothingMode = SmoothingMode.AntiAlias;
                    graphic.FillEllipse(brush, 1, 1, 30, 30);
                    graphic.DrawLines(stroke, new[] { new Point(7, 20), new Point(12, 15), new Point(16, 19), new Point(24, 11) });
                }
                var handle = bitmap.GetHicon();
                try { return (Icon)Icon.FromHandle(handle).Clone(); }
                finally { DestroyIcon(handle); }
            }
        }

        [DllImport("user32.dll")]
        static extern bool DestroyIcon(IntPtr icon);

        protected override void Dispose(bool disposing)
        {
            if (disposing && !disposed)
            {
                disposed = true;
                timer.Dispose();
                closing.Cancel();
                collector.Dispose();
                tray.Dispose();
                menu.Dispose();
                foreach (var icon in icons) icon.Dispose();
                closing.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}

