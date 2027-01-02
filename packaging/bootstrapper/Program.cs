using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Runtime.Versioning;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Threading;
using RecastBootstrapper.UI;

// Without this, a csc-built program runs with .NET 4.0 behaviour and WPF ignores per-monitor scaling.
[assembly: TargetFramework(".NETFramework,Version=v4.8", FrameworkDisplayName = ".NET Framework 4.8")]
[assembly: AssemblyTitle("Recast Setup")]
[assembly: AssemblyProduct("Recast")]

namespace RecastBootstrapper
{
    internal static class Program
    {
        private const string EmbeddedModelManifest = "RecastBootstrapper.model-assets.json";
        private const string EmbeddedRuntimeManifest = "RecastBootstrapper.runtime-assets.json";
        private const string EmbeddedAppVersion = "RecastBootstrapper.app-version.txt";
        private const string EmbeddedAppSetup = "RecastBootstrapper.Recast-App-Setup.exe";
        private const string EmbeddedAppInputs = "RecastBootstrapper.app-inputs.zip";
        private const string SetupMutexName = @"Local\RecastOnlineSetup";

        [STAThread]
        private static int Main(string[] args)
        {
            using (var setupMutex = new Mutex(false, SetupMutexName))
            {
                bool ownsMutex = false;
                try { ownsMutex = setupMutex.WaitOne(0); }
                catch (AbandonedMutexException) { ownsMutex = true; }
                if (!ownsMutex)
                {
                    string message = "Another Recast Setup is already running. Finish or close it before starting another setup.";
                    bool unattended = args != null && args.Any(arg => String.Equals(arg, "--unattended", StringComparison.OrdinalIgnoreCase));
                    if (unattended) Console.Error.WriteLine(message);
                    else MessageBox.Show(message, "Recast Setup", MessageBoxButton.OK, MessageBoxImage.Information);
                    return 1;
                }

                try
                {
                    ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2 on .NET Framework 4.x
                    if (args != null && args.Any(arg => String.Equals(arg, "--unattended", StringComparison.OrdinalIgnoreCase)))
                        return RunUnattended(args);

                    return RunWindow(args ?? new string[0]);
                }
                finally { setupMutex.ReleaseMutex(); }
            }
        }

        private static int RunWindow(string[] args)
        {
            // XAML names this assembly; keep that working when the downloaded file was renamed.
            AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs e)
            {
                Assembly self = typeof(Program).Assembly;
                return new AssemblyName(e.Name).Name == self.GetName().Name ? self : null;
            };
            string shots = GetArg(args, "--ui-shots");
            string demo = shots != null ? "fail" : GetArg(args, "--ui-demo")
                ?? (args.Any(a => String.Equals(a, "--ui-demo", StringComparison.OrdinalIgnoreCase)) ? "ok" : null);

            Application app = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
            app.DispatcherUnhandledException += delegate(object sender, DispatcherUnhandledExceptionEventArgs e)
            {
                MessageBox.Show(Preflight.Reason(e.Exception), "Recast Setup", MessageBoxButton.OK, MessageBoxImage.Error);
                // Before the window is up there is nothing to return to.
                if (app.MainWindow != null && app.MainWindow.IsLoaded) e.Handled = true;
            };
            try
            {
                RuntimeManifest runtime = LoadRuntimeManifest();
                ModelSelection models = LoadModelCatalog();
                IInstallRunner runner = demo == null ? (IInstallRunner)new EngineRunner(runtime, models)
                    : new DemoRunner(runtime, models, demo == "fail", shots == null ? 1 : 3);
                SetupWindow setup = new SetupWindow(runner, runtime, models, AppVersion(), EmbeddedAppSetupBytes(), demo != null);
                if (shots != null) UiDemo.Shoot(setup, shots);
                if (demo == null && args.Any(a => String.Equals(a, "--update", StringComparison.OrdinalIgnoreCase)))
                    setup.UpdateWhenShown(GetArg(args, "--app-dir"));
                app.Run(setup.Window);
                return 0;
            }
            catch (Exception error)
            {
                MessageBox.Show("Recast Setup could not start: " + Preflight.Reason(error), "Recast Setup", MessageBoxButton.OK, MessageBoxImage.Error);
                return 1;
            }
        }

        internal static string ReadEmbeddedText(string resourceName)
        {
            using (Stream input = typeof(Program).Assembly.GetManifestResourceStream(resourceName))
            {
                if (input == null) throw new InvalidDataException("Missing embedded resource: " + resourceName);
                using (StreamReader reader = new StreamReader(input, Encoding.UTF8)) return reader.ReadToEnd();
            }
        }

        internal static Stream OpenEmbeddedAppSetup()
        {
            return typeof(Program).Assembly.GetManifestResourceStream(EmbeddedAppSetup);
        }

        internal static Stream OpenEmbeddedAppInputs()
        {
            return typeof(Program).Assembly.GetManifestResourceStream(EmbeddedAppInputs);
        }

        internal static long EmbeddedAppSetupBytes()
        {
            using (Stream input = OpenEmbeddedAppSetup())
                return input == null ? 0 : input.Length;
        }

        internal static string AppVersion()
        {
            return ReadEmbeddedText(EmbeddedAppVersion).Trim();
        }

        internal static ModelSelection LoadModelCatalog()
        {
            return ModelCatalog.Parse(ReadEmbeddedText(EmbeddedModelManifest));
        }

        internal static RuntimeManifest LoadRuntimeManifest()
        {
            return RuntimeCatalog.Parse(ReadEmbeddedText(EmbeddedRuntimeManifest));
        }

        private static int RunUnattended(string[] args)
        {
            string logPath = null;
            try
            {
                string version = AppVersion();
                RuntimeManifest runtime = LoadRuntimeManifest();
                ModelSelection models = LoadModelCatalog();

                string appDir = GetArg(args, "--app-dir")
                    ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Recast");
                string tempDir = GetArg(args, "--temp-dir")
                    ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "SetupCache");
                string modelDir = ResolveUnattendedModelPath(
                    GetArg(args, "--model-dir"), Preflight.LocalData("Recast", "data"), appDir);
                string optionalArg = GetArg(args, "--optional") ?? "";
                logPath = GetArg(args, "--log");
                bool noLaunch = args.Any(a => String.Equals(a, "--no-launch", StringComparison.OrdinalIgnoreCase));

                string[] optionalKeys = optionalArg
                    .Split(new char[] { ',' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(s => s.Trim())
                    .Where(s => !String.IsNullOrWhiteSpace(s))
                    .ToArray();

                Action<string> writeLog = delegate(string line)
                {
                    string stamped = "[" + DateTime.Now.ToString("HH:mm:ss") + "] " + line;
                    Console.WriteLine(stamped);
                    if (!String.IsNullOrWhiteSpace(logPath))
                    {
                        try
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(logPath)));
                            File.AppendAllText(logPath, stamped + Environment.NewLine, new UTF8Encoding(false));
                        }
                        catch { }
                    }
                };

                writeLog("Starting Recast v" + version + " online install (unattended)");
                OnlineInstallEngine engine = new OnlineInstallEngine(runtime, models, OpenEmbeddedAppSetup, OpenEmbeddedAppInputs);
                InstallOptions options = new InstallOptions {
                    Version = version,
                    AppDir = Path.GetFullPath(appDir),
                    TempRoot = Path.GetFullPath(tempDir),
                    ModelsDir = Path.GetFullPath(modelDir),
                    OptionalModelKeys = optionalKeys,
                    DesktopShortcut = args.Any(a => String.Equals(a, "--desktop-shortcut", StringComparison.OrdinalIgnoreCase))
                };
                IProgress<SetupStatus> progress = new UnattendedProgress(writeLog);
                Preflight.Check(options, models);
                engine.RunAsync(options, progress, CancellationToken.None).GetAwaiter().GetResult();
                writeLog("SUCCESS: Recast v" + version + " installed cleanly.");

                if (!noLaunch)
                {
                    string exe = Path.Combine(appDir, "Recast.exe");
                    if (File.Exists(exe)) Process.Start(new ProcessStartInfo(exe) { WorkingDirectory = appDir });
                }
                return 0;
            }
            catch (Exception error)
            {
                string message = "FAILED: " + error.GetBaseException().Message;
                Console.Error.WriteLine(message);
                if (!String.IsNullOrWhiteSpace(logPath))
                {
                    try { File.AppendAllText(logPath, message + Environment.NewLine, new UTF8Encoding(false)); } catch { }
                }
                return 1;
            }
        }

        private static string GetArg(string[] args, string prefix)
        {
            string key = prefix + "=";
            foreach (string arg in args)
            {
                if (arg.StartsWith(key, StringComparison.OrdinalIgnoreCase))
                    return arg.Substring(key.Length);
            }
            return null;
        }

        internal static string ResolveUnattendedModelPath(string requested, string dataDir, string appDir)
        {
            return String.IsNullOrWhiteSpace(requested) ? Preflight.SavedModelPath(dataDir, appDir) : requested;
        }

        // Writes on the reporting thread: Progress<T> would hand lines to the thread pool, out of order and after "SUCCESS".
        private sealed class UnattendedProgress : IProgress<SetupStatus>
        {
            private readonly Action<string> write;
            private int percent = -1;
            private string stage;

            public UnattendedProgress(Action<string> write) { this.write = write; }

            public void Report(SetupStatus status)
            {
                if (status == null) return;
                lock (write)
                {
                    if (status.Percent != percent || status.StageId != stage)
                    {
                        percent = status.Percent;
                        stage = status.StageId;
                        write(percent + "% - " + status.Message);
                    }
                    if (status.LogLine != null && status.LogLine != status.Message) write(status.LogLine);
                }
            }
        }
    }
}
