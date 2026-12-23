using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace ImdcTray
{
    enum Lamp { Yellow, Green, Red, Gray }

    sealed class Reading
    {
        internal static readonly TimeSpan FreshLimit = TimeSpan.FromSeconds(5);
        internal static readonly TimeSpan ClosedLimit = TimeSpan.FromSeconds(20);
        internal readonly Lamp Lamp;
        internal readonly string State, Reason, Session, Run;
        internal readonly DateTimeOffset? Observed;
        readonly DateTimeOffset sampled;
        readonly long started;

        Reading(Lamp lamp, string state, string reason, string session, string run,
                DateTimeOffset? observed, DateTimeOffset now)
        {
            Lamp = lamp;
            State = state;
            Reason = reason;
            Session = session;
            Run = run;
            Observed = observed;
            sampled = now;
            started = Stopwatch.GetTimestamp();
        }

        internal static Reading Unknown(string reason, DateTimeOffset now)
        {
            return new Reading(Lamp.Yellow, "UNKNOWN", reason, null, null, null, now);
        }

        internal static Reading Closed(DateTimeOffset now)
        {
            return new Reading(Lamp.Gray, "STOPPED_CLEAN", null, null, null, null, now);
        }

        internal static Reading LocalStatus(string state, string reason, DateTimeOffset now)
        {
            return new Reading(state == "RECOVERING" ? Lamp.Yellow : Lamp.Gray,
                               state, reason, null, null, null, now);
        }

        internal bool Expired(DateTimeOffset now)
        {
            if (!Observed.HasValue && Lamp != Lamp.Gray) return false;
            var elapsed = TimeSpan.FromSeconds((Stopwatch.GetTimestamp() - started)
                                               / (double)Stopwatch.Frequency);
            var age = now - (Observed ?? sampled);
            var limit = Observed.HasValue ? FreshLimit : ClosedLimit;
            return now < sampled || age > limit || elapsed > limit - (sampled - (Observed ?? sampled));
        }

        internal static Reading FromSnapshot(Dictionary<string, object> snapshot, DateTimeOffset now)
        {
            DateTimeOffset at;
            var stamp = Json.Text(snapshot, "observed_at");
            if (stamp == null || !Regex.IsMatch(stamp, @"(?:Z|[+-]\d{2}:\d{2})$")
                || !DateTimeOffset.TryParse(stamp, CultureInfo.InvariantCulture, DateTimeStyles.None, out at)
                || at > now || now - at > FreshLimit)
                return Unknown("stale_snapshot", now);

            var state = Json.Text(snapshot, "state") ?? "UNKNOWN";
            var health = Json.Child(snapshot, "health");
            var session = Json.Text(health, "session_state");
            var run = Json.Text(snapshot, "run_id");
            var capture = Json.Child(health, "capture");
            var storage = Json.Text(Json.Child(snapshot, "storage"), "status");
            var reason = Json.Text(health, "stop_reason");
            var recovery = Json.Child(health, "recovery_watchdog");
            var recovering = Json.Text(recovery, "state") == "RECOVERING";
            var lamp = Lamp.Yellow;

            if (String.IsNullOrWhiteSpace(run) || String.IsNullOrWhiteSpace(Json.Text(snapshot, "boot_id"))
                || Json.Flag(snapshot, "synthetic", true))
                return Unknown("identity_unverified", now);
            if (state == "STOPPED_CLEAN") lamp = Lamp.Gray;
            else if (state == "FAULT" || state == "FAILED" || state == "STOP_BLOCKED"
                     || session == "FAULT" || storage == "STOP_REQUIRED")
                lamp = Lamp.Red;
            else if (state == "RUNNING" || state == "DEGRADED")
            {
                if (Json.Flag(capture, "WriterAlive", false) || Json.Positive(capture, "QueueOverflow")
                    || Json.Positive(capture, "DroppedEvents") || Json.Positive(capture, "CaptureErrors"))
                {
                    lamp = Lamp.Red;
                    state = "FAULT";
                    reason = reason ?? "capture_queue_or_writer_error";
                }
                else if (state == "RUNNING" && session == "CONNECTED" && Json.Flag(capture, "WriterAlive", true)
                         && storage == "HEALTHY")
                {
                    lamp = Lamp.Green;
                    if (Json.Flag(health,"background_work_paused",true))
                        reason = reason ?? "background_io_paused";
                }
                else
                {
                    state = "DEGRADED";
                    if (storage == "CHECK_RETRY") reason = reason ?? "resource_retry";
                    if (session != "CONNECTED") reason = reason ?? "session_not_connected";
                }
            }
            if (recovering && state == "STARTING")
            {
                state = "RECOVERING";
                reason = Json.Text(recovery,"reason");
            }
            return new Reading(lamp, state, reason, session, run, at, now);
        }
    }

    static class Json
    {
        internal static Dictionary<string, object> Load(string source)
        {
            var result = new JavaScriptSerializer { MaxJsonLength = 1048576, RecursionLimit = 64 }
                .DeserializeObject(source) as Dictionary<string, object>;
            if (result == null) throw new InvalidDataException();
            return result;
        }

        static object Item(Dictionary<string, object> values, string key)
        {
            object value;
            return values != null && values.TryGetValue(key, out value) ? value : null;
        }

        internal static string Text(Dictionary<string, object> values, string key)
        {
            return Item(values, key) as string;
        }

        internal static Dictionary<string, object> Child(Dictionary<string, object> values, string key)
        {
            return Item(values, key) as Dictionary<string, object>;
        }

        internal static bool Flag(Dictionary<string, object> values, string key, bool expected)
        {
            return Object.Equals(Item(values, key), expected);
        }

        internal static bool Positive(Dictionary<string, object> values, string key)
        {
            var value = Item(values, key);
            return Object.Equals(value, true) || (value is int && (int)value > 0)
                || (value is long && (long)value > 0);
        }
    }

    sealed class Words
    {
        readonly Dictionary<string, object> catalog, overlay;

        internal Words(string folder, string candidateCatalog = null)
        {
            catalog = Json.Load(File.ReadAllText(candidateCatalog ?? Path.Combine(folder, "..", "..", "research",
                "independent_market_collector_zh_tw_20261208_001", "dashboard", "src", "zh-TW.json")));
            overlay = Json.Load(File.ReadAllText(Path.Combine(folder, "tray.zh-TW.json")));
        }

        internal string this[string key] { get { return Json.Text(overlay, key); } }
        internal string State(string key) { return Json.Text(Json.Child(overlay, "states"), key) ?? Json.Text(Json.Child(catalog, "states"), key) ?? this["unknown"]; }

        internal string Reason(string reason)
        {
            var key = reason.Split(':')[0];
            var translated = Json.Text(Json.Child(catalog, "reasons"), reason)
                ?? Json.Text(Json.Child(catalog, "reasons"), key)
                ?? Json.Text(Json.Child(overlay, "reasons"), key);
            if (translated != null) return translated;
            return Regex.IsMatch(key, @"^[A-Za-z][A-Za-z0-9_.-]{0,79}$")
                ? String.Format(CultureInfo.InvariantCulture, this["unknown_code"], key)
                : this["unknown_reason"];
        }
    }

    sealed class CollectorAccess : IDisposable
    {
        readonly string operations;
        readonly HttpClient http;
        internal CollectorAccess(string folder)
        {
            operations = Path.GetFullPath(Path.Combine(folder, "..", "collector-operations"));
            http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false });
            http.Timeout = TimeSpan.FromSeconds(2);
            http.MaxResponseContentBufferSize = 1048576;
        }

        internal static Uri ParseDashboard(string content)
        {
            foreach (var line in content.Split('\n'))
            {
                Uri uri;
                if (line.StartsWith("URL=", StringComparison.OrdinalIgnoreCase)
                    && Uri.TryCreate(line.Substring(4).Trim(), UriKind.Absolute, out uri)
                    && uri.Scheme == Uri.UriSchemeHttp && uri.Host == "127.0.0.1" && uri.Port >= 1024
                    && uri.PathAndQuery == "/" && uri.Fragment == "" && uri.UserInfo == "")
                    return uri;
            }
            throw new InvalidDataException();
        }

        internal Uri Dashboard()
        {
            return ParseDashboard(File.ReadAllText(Path.Combine(operations, "Open Dashboard.url")));
        }

        internal async Task<Reading> ReadApi(CancellationToken cancel)
        {
            try
            {
                using (var response = await http.GetAsync(new Uri(Dashboard(), "api/status"), cancel).ConfigureAwait(false))
                {
                    response.EnsureSuccessStatusCode();
                    var body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                    return Reading.FromSnapshot(Json.Load(body), DateTimeOffset.UtcNow);
                }
            }
            catch (Exception error)
            {
                if (!(error is HttpRequestException || error is OperationCanceledException
                      || error is IOException || error is ArgumentException || error is InvalidOperationException
                      || error is UnauthorizedAccessException)) throw;
                return Reading.Unknown("status_unavailable", DateTimeOffset.UtcNow);
            }
        }

        internal static bool IsCleanStop(string text, Words words)
        {
            var expected = "狀態：" + words.State("STOPPED_CLEAN");
            foreach (var entry in text.Split('\n'))
            {
                var line = entry.Trim();
                if (line == "狀態：STOPPED_CLEAN" || line == expected) return true;
            }
            return false;
        }

        internal Task<bool> VerifyClosed(Words words)
        {
            return Task.Run(async () => await ReadLocalStatus(words).ConfigureAwait(false) != null);
        }

        internal Task<Reading> ReadLocalStatus(Words words)
        {
            return Task.Run(async () =>
            {
                using (var process = StartBatch("Collector Status.bat", true))
                {
                    var text = process.StandardOutput.ReadToEndAsync();
                    var error = process.StandardError.ReadToEndAsync();
                    // The existing status entry has its own 10-second CLI bound. No process is terminated here.
                    if (!process.WaitForExit(12000)) return null;
                    var output = await text.ConfigureAwait(false);
                    if (process.ExitCode != 0 || !String.IsNullOrWhiteSpace(await error.ConfigureAwait(false))) return null;
                    return ParseLocalStatus(output,words,DateTimeOffset.UtcNow);
                }
            });
        }

        internal static Reading ParseLocalStatus(string output, Words words, DateTimeOffset now)
        {
            var match = Regex.Match(output, @"(?m)^可靠性代碼：([a-zA-Z0-9_-]+),([a-zA-Z0-9_-]+),([a-zA-Z0-9_-]+)\r?$");
            if (match.Success && match.Groups[2].Value == "RECOVERING")
                return Reading.LocalStatus("RECOVERING",match.Groups[3].Value,now);
            if (!IsCleanStop(output,words)) return null;
            if (!match.Success) return Reading.Closed(now);
            var stop = match.Groups[1].Value;
            if (stop != "SAFETY_STOPPED" && stop != "OPERATOR_STOPPED") stop = "STOPPED_CLEAN";
            string reason = match.Groups[3].Value;
            return Reading.LocalStatus(stop,reason == "-" ? null : reason,now);
        }

        internal Task<int> Operate(bool stop)
        {
            return Task.Run(() =>
            {
                using (var process = StartBatch(stop ? "Stop Collector.bat" : "Start Collector.bat", false))
                {
                    process.WaitForExit();
                    return process.ExitCode;
                }
            });
        }

        Process StartBatch(string name, bool captureOutput)
        {
            var path = Path.Combine(operations, name);
            if (!File.Exists(path)) throw new FileNotFoundException();
            // cmd expands percent variables inside quoted paths; use the fixed name from its working directory.
            var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"), "/d /s /c \"\"" + name + "\"\"")
            {
                WorkingDirectory = operations,
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = captureOutput, RedirectStandardError = captureOutput
            };
            start.EnvironmentVariables["COLLECTOR_NO_PAUSE"] = "1";
            if (captureOutput)
            {
                start.StandardOutputEncoding = Encoding.UTF8;
                start.StandardErrorEncoding = Encoding.UTF8;
            }
            return Process.Start(start);
        }

        public void Dispose() { http.Dispose(); }
    }
}
