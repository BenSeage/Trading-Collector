using ImdcTray;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

static class TrayTests
{
    static void Need(bool condition, string failure)
    {
        if (!condition) throw new Exception(failure);
    }

    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--probe")
        {
            var evidence = RegisteredWindow(UInt32.Parse(args[1], CultureInfo.InvariantCulture));
            if (evidence == null) return 4;
            Console.WriteLine(evidence);
            return 0;
        }

        if (args.Length == 2 && args[0] == "--mutex-child")
        {
            using (var mutex = new TraySingleton(args[1])) return mutex.Owned ? 0 : 3;
        }
        try
        {
            if (args.Length == 1 && args[0] == "--native")
            {
                VerifyExplorerRecovery();
                Console.WriteLine("PASS Explorer notification-area registration and TaskbarCreated re-registration");
                return 0;
            }
            var folder = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".."));
            var words = new Words(folder);
            VerifyStatus(words);
            VerifySingleton();
            VerifyOperationAndResponsiveness(words);
            Console.WriteLine("PASS state colors, freshness, closed fallback, Chinese catalog, mutex and non-blocking launches");
            return 0;
        }
        catch (Exception error) { Console.Error.WriteLine(error); return 1; }
    }

    static Dictionary<string, object> Snapshot(DateTimeOffset at)
    {
        return Json.Load("{\"observed_at\":\"" + at.ToString("o", CultureInfo.InvariantCulture)
                         + "\",\"state\":\"RUNNING\",\"run_id\":\"FIXTURE\",\"boot_id\":\"FIXTURE-BOOT\","
                         + "\"storage\":{\"status\":\"HEALTHY\"},\"health\":{\"session_state\":\"CONNECTED\","
                         + "\"capture\":{\"WriterAlive\":true,\"QueueOverflow\":0}}}");
    }

    static void VerifyStatus(Words words)
    {
        var now = DateTimeOffset.UtcNow;
        var valid = Snapshot(now);
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Green, "green fresh running");
        Need(Reading.FromSnapshot(valid, now.AddSeconds(6)).Lamp == Lamp.Yellow, "expired snapshot");
        Need(Reading.FromSnapshot(valid, now.AddSeconds(-1)).Lamp == Lamp.Yellow, "future snapshot");
        var aged = Reading.FromSnapshot(valid, now.AddSeconds(4));
        Need(aged.Expired(now.AddSeconds(6)) && aged.Expired(now.AddSeconds(-1)), "expires on time or clock rollback");
        valid["state"] = "STARTING";
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Yellow, "starting");
        valid["state"] = "STOPPING";
        var capture = Json.Child(Json.Child(valid, "health"), "capture");
        capture["WriterAlive"] = false;
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Yellow, "stopping writer exit is expected");
        valid["state"] = "DEGRADED";
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Red, "confirmed writer fault");
        capture["WriterAlive"] = true;
        capture["QueueOverflow"] = 1;
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Red, "confirmed queue fault");
        capture["QueueOverflow"] = 0;
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Yellow, "degraded non-core");
        valid["state"] = "STOP_BLOCKED";
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Red, "confirmed blocked stop");
        valid.Remove("boot_id");
        Need(Reading.FromSnapshot(valid, now).Lamp == Lamp.Yellow, "no run identity");
        Need(Reading.Unknown("status_unavailable", now).Lamp == Lamp.Yellow, "no HTTP is not stopped");
        Need(Reading.Closed(now).Lamp == Lamp.Gray && Reading.Closed(now).Expired(now.AddSeconds(21)), "verified close expires");
        Need(CollectorAccess.IsCleanStop("狀態：STOPPED_CLEAN\r\n", words), "legacy closed receipt");
        Need(CollectorAccess.IsCleanStop("狀態：已正常停止\r\n", words), "localized closed receipt");
        Need(!CollectorAccess.IsCleanStop("狀態：STOP_BLOCKED\r\n", words), "blocked is not closed");
        Need(!CollectorAccess.IsCleanStop("上一筆：STOPPED_CLEAN\r\n", words), "mere historic text");
        Need(words.State("RUNNING") == "運行中" && words.Reason("resource_scan_timeout") == "資源掃描逾時", "shared catalog");
        Need(!words.Reason("NEW_CODE: private diagnostics").Contains("private diagnostics"), "reason redaction");
        Need(CollectorAccess.ParseDashboard("[InternetShortcut]\nURL=http://127.0.0.1:5191/").Port == 5191, "official URL");
        try
        {
            CollectorAccess.ParseDashboard("URL=http://example.invalid:5191/");
            throw new Exception("non-loopback was accepted");
        }
        catch (InvalidDataException) { }
    }

    static int ChildLock(string name)
    {
        using (var process = Process.Start(new ProcessStartInfo(Application.ExecutablePath, "--mutex-child " + name)
        { UseShellExecute = false, CreateNoWindow = true }))
        {
            Need(process.WaitForExit(5000), "singleton child bound");
            return process.ExitCode;
        }
    }

    static void VerifySingleton()
    {
        var name = @"Local\IMDC-Tray-Test-" + Guid.NewGuid().ToString("N");
        using (var mutex = new TraySingleton(name))
        {
            Need(mutex.Owned && ChildLock(name) == 3, "second process rejected");
        }
        Need(ChildLock(name) == 0, "lock released");
    }

    static void VerifyOperationAndResponsiveness(Words words)
    {
        var temp = Path.Combine(Path.GetTempPath(), "imdc-tray-" + Guid.NewGuid().ToString("N"));
        var tray = Path.Combine(temp, "collector-tray");
        var operations = Path.Combine(temp, "collector-operations");
        Directory.CreateDirectory(tray);
        Directory.CreateDirectory(operations);
        try
        {
            File.WriteAllText(Path.Combine(operations, "Collector Status.bat"),
                "@echo off\r\nchcp 65001 >nul\r\necho 狀態：已正常停止\r\n", new UTF8Encoding(false));
            File.WriteAllText(Path.Combine(operations, "Start Collector.bat"),
                "@echo off\r\npowershell.exe -NoProfile -Command \"Start-Sleep -Milliseconds 900\"\r\necho start>requested\r\n");
            File.WriteAllText(Path.Combine(operations, "Stop Collector.bat"),
                "@echo off\r\necho stop>requested\r\n");
            using (var access = new CollectorAccess(tray))
            {
                Need(access.VerifyClosed(words).GetAwaiter().GetResult(), "actual batch UTF-8 status parsing");
                using (var timer = new System.Windows.Forms.Timer { Interval = 30 })
                {
                    int ticks = 0;
                    timer.Tick += (_, __) => ticks++;
                    timer.Start();
                    var command = access.Operate(false);
                    Need(!command.IsCompleted, "launch returned promptly");
                    var elapsed = Stopwatch.StartNew();
                    while (!command.IsCompleted && elapsed.ElapsedMilliseconds < 6000)
                    {
                        Application.DoEvents();
                        Thread.Sleep(10);
                    }
                    Need(command.IsCompleted && command.GetAwaiter().GetResult() == 0 && ticks > 2,
                         "UI timer kept ticking during fake start");
                }
                Need(File.ReadAllText(Path.Combine(operations, "requested")).Trim() == "start", "fixed fake start");
                Need(access.Operate(true).GetAwaiter().GetResult() == 0
                     && File.ReadAllText(Path.Combine(operations, "requested")).Trim() == "stop", "fixed fake stop");
            }
        }
        finally
        {
            foreach (var name in new[] { "Collector Status.bat", "Start Collector.bat", "Stop Collector.bat", "requested" })
                File.Delete(Path.Combine(operations, name));
            Directory.Delete(operations);
            Directory.Delete(tray);
            Directory.Delete(temp);
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Identifier { internal uint Size; internal IntPtr Window; internal uint Id; internal Guid Guid; }

    [StructLayout(LayoutKind.Sequential)]
    struct Rect { internal int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct NotifyData
    {
        internal uint Size;
        internal IntPtr Window;
        internal uint Id, Flags, Message;
        internal IntPtr Icon;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] internal string Tip;
        internal uint State, StateMask;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] internal string Info;
        internal uint Version;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] internal string Title;
        internal uint InfoFlags;
        internal Guid Guid;
        internal IntPtr BalloonIcon;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern uint RegisterWindowMessage(string name);
    [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hwnd, uint message, IntPtr wparam, IntPtr lparam);
    [DllImport("shell32.dll")] static extern int Shell_NotifyIconGetRect(ref Identifier identity, out Rect rect);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern bool Shell_NotifyIcon(uint action, ref NotifyData data);

    static bool Registered(ref Identifier id)
    {
        Rect rect;
        return Shell_NotifyIconGetRect(ref id, out rect) == 0 && rect.Right > rect.Left && rect.Bottom > rect.Top;
    }

    delegate bool WindowVisitor(IntPtr hwnd, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowVisitor callback, IntPtr parameter);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId);

    static string RegisteredWindow(uint owner)
    {
        string evidence = null;
        EnumWindows((window, _) =>
        {
            uint pid;
            GetWindowThreadProcessId(window, out pid);
            if (pid != owner) return true;
            for (uint icon = 1; icon <= 8; icon++)
            {
                var registration = new Identifier { Size = (uint)Marshal.SizeOf(typeof(Identifier)), Window = window, Id = icon };
                if (Registered(ref registration))
                {
                    evidence = "Explorer registered tray PID=" + owner + " HWND=" + window.ToInt64() + " icon=" + icon;
                    return false;
                }
            }
            return true;
        }, IntPtr.Zero);
        return evidence;
    }


    static void VerifyExplorerRecovery()
    {
        using (var icon = new NotifyIcon { Text = "行情收集系統匣驗證", Icon = SystemIcons.Information, Visible = true })
        {
            const BindingFlags fields = BindingFlags.NonPublic | BindingFlags.Instance;
            var hwnd = ((NativeWindow)typeof(NotifyIcon).GetField("window", fields).GetValue(icon)).Handle;
            var id = (int)typeof(NotifyIcon).GetField("id", fields).GetValue(icon);
            var registration = new Identifier { Size = (uint)Marshal.SizeOf(typeof(Identifier)), Window = hwnd, Id = (uint)id };
            Need(Registered(ref registration), "actual Explorer registration");
            var deletion = new NotifyData { Size = (uint)Marshal.SizeOf(typeof(NotifyData)), Window = hwnd, Id = (uint)id };
            Need(Shell_NotifyIcon(2, ref deletion), "remove only the test icon to model Explorer losing registrations");
            Need(!Registered(ref registration), "Explorer confirmed test icon removal");
            SendMessage(hwnd, RegisterWindowMessage("TaskbarCreated"), IntPtr.Zero, IntPtr.Zero);
            Need(Registered(ref registration), "same NotifyIcon re-registered in Explorer");
        }
    }
}


