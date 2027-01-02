#if UI_TESTS
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using RecastBootstrapper;
using RecastBootstrapper.UI;

internal static partial class BootstrapperTests
{
    private static void TestUiPreflight(string root)
    {
        string app = Path.Combine(root, "Recast");
        string data = Path.Combine(root, "data");
        string legacy = Path.Combine(app, "app", "models");
        string nested = Path.Combine(legacy, "buffalo_l");
        Directory.CreateDirectory(nested);
        Directory.CreateDirectory(data);
        string current = Path.Combine(data, "models.path");
        string old = Path.Combine(app, "models.path");
        File.WriteAllText(current, @"\not-fully-rooted");
        File.WriteAllText(old, @"C:relative");
        Assert(Preflight.SavedModelPath(data, app) == Path.Combine(data, "models"), "accepted relative path or empty legacy folder");
        File.WriteAllText(Path.Combine(nested, "model"), "x");
        Assert(Preflight.SavedModelPath(data, app) == legacy, "populated nested model directory lost");
        File.WriteAllText(old, data + "\\\r\nextra");
        Assert(Preflight.SavedModelPath(data, app) == data, "old models.path ignored");
        File.WriteAllText(current, legacy + "\r\n");
        Assert(Preflight.SavedModelPath(data, app) == legacy, "current preference should win");
        Assert(Program.ResolveUnattendedModelPath(null, data, app) == legacy, "unattended setup ignored the saved model folder");
        Assert(Program.ResolveUnattendedModelPath(root + "\\requested", data, app) == root + "\\requested",
            "explicit unattended model folder was ignored");
        InstallOptions options = Preflight.Folders("1", app + "\\", root + "\\", legacy + "\\");
        Assert(options.AppDir == app && options.ModelsDir == legacy && options.TempRoot == root, "trailing slashes remain");
        Assert(Preflight.Overlap(options) == null, "legacy models blocked by options screen");
        OnlineInstallEngine.ValidateFolders(app, root, legacy, "1");

        ModelSelection models = Program.LoadModelCatalog();
        File.WriteAllBytes(Path.Combine(legacy, "buffalo_l.zip.part"), new byte[10]);
        long missing;
        var drive = Preflight.Drives(options, models, out missing).Single();
        long downloads = models.Recommended.Sum(a => a.Bytes) - 10;
        Assert(missing == downloads, "UI missed the resumable prefix");
        long expected = downloads + models.PostInstall.Sum(a => a.Bytes);
        Assert(drive.Needed == OnlineInstallEngine.VolumeNeeds(app, root, legacy, expected).Single().Needed,
            "UI and engine disagree on extraction or merged model outputs");
    }

    private static void TestStagingJunction()
    {
        string junction = Path.Combine(Path.GetDirectoryName(typeof(BootstrapperTests).Assembly.Location), "junction");
        Assert((File.GetAttributes(junction) & FileAttributes.ReparsePoint) != 0, "missing test junction");
        AssertThrows<IOException>(() => OnlineInstallEngine.PrepareStaging(junction), "staging junction accepted");
        Assert(!File.Exists(Path.Combine(junction, ".recast-bootstrapper-cache")), "wrote a marker through the junction");
    }

    private sealed class LogRunner : IInstallRunner
    {
        internal readonly TaskCompletionSource<bool> Complete = new TaskCompletionSource<bool>();
        public IList<ItemProgress> Plan(InstallOptions options) { return new ItemProgress[0]; }
        public void Check(InstallOptions options) { }
        public Task Run(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken token)
        {
            for (int i = 0; i < 501; i++)
                progress.Report(new SetupStatus { StageId = "downloads", LogLine = "file " + i });
            progress.Report(new SetupStatus { StageId = "verify", LogLine = "checking" });
            return Complete.Task;
        }
    }

    private static void TestWindow(string root)
    {
        // Run the actual XAML in a dispatcher without showing a window or launching setup.
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        var runner = new LogRunner();
        var setup = new SetupWindow(runner, Program.LoadRuntimeManifest(), Program.LoadModelCatalog(), "1", 10, true);
        Func<string, object> part = setup.Window.FindName;
        ((Button)part("Customize")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        string folder = Path.Combine(root, "new app");
        ((TextBox)part("AppPath")).Text = folder;
        ((TextBox)part("ModelPath")).Text = Path.Combine(root, "models");
        ((TextBox)part("TempPath")).Text = Path.Combine(root, "temp");
        setup.DemoCustom(true);
        ((Button)part("Back")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        string summary = ((TextBlock)part("WelcomeFolder")).Text;
        Assert(summary.Contains(folder) && summary.Contains("selected models"), "custom choices missing from welcome");
        var output = (ListBox)part("Terminal");
        Task install = setup.InstallAsync();
        var frame = new DispatcherFrame();
        var limit = DateTime.UtcNow.AddSeconds(10);
        var tick = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(30) };
        tick.Tick += delegate
        {
            if (output.Items.Count >= 504) runner.Complete.TrySetResult(true);
            if (install.IsCompleted || DateTime.UtcNow >= limit) frame.Continue = false;
        };
        tick.Start();
        Dispatcher.PushFrame(frame);
        tick.Stop();
        Assert(install.IsCompleted, "repaint or simulated installation stalled");
        install.GetAwaiter().GetResult();
        Assert(setup.Current == SetupWindow.Screen.Finished, "mock install failed");
        Assert(output.Items.Count == 504 && output.Items.Cast<TerminalLine>().Count(l => l.Text.StartsWith("\u2500")) == 2,
            "terminal duplicated stage banners or dropped lines");
        app.Shutdown();
    }
}
#endif
