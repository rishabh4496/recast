using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace RecastBootstrapper.UI
{
    internal interface IInstallRunner
    {
        IList<ItemProgress> Plan(InstallOptions options);
        void Check(InstallOptions options);
        Task Run(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken token);
    }

    internal sealed class EngineRunner : IInstallRunner
    {
        private readonly RuntimeManifest runtime;
        private readonly ModelSelection models;

        public EngineRunner(RuntimeManifest runtime, ModelSelection models) { this.runtime = runtime; this.models = models; }

        private OnlineInstallEngine Engine() { return new OnlineInstallEngine(runtime, models, Program.OpenEmbeddedAppSetup, Program.OpenEmbeddedAppInputs); }
        public IList<ItemProgress> Plan(InstallOptions options) { return Engine().PlanItems(options); }
        public void Check(InstallOptions options) { Preflight.Check(options, models); }
        public Task Run(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken token)
        {
            return Engine().RunAsync(options, progress, token);
        }
    }

    // Takes status from any thread and keeps only what the next repaint needs, so the engine can never flood the window.
    internal sealed class StatusInbox : IProgress<SetupStatus>
    {
        internal sealed class Batch
        {
            public SetupStatus Latest;
            public List<ItemProgress> Items;
            public List<KeyValuePair<string, string>> Lines;   // stage id, text
        }

        private const int LinesPerRepaint = 250;
        private const int MaximumWaiting = 4000;
        private readonly object sync = new object();
        private readonly Dictionary<string, ItemProgress> items = new Dictionary<string, ItemProgress>(StringComparer.OrdinalIgnoreCase);
        private readonly List<string> order = new List<string>();
        private readonly Queue<KeyValuePair<string, string>> lines = new Queue<KeyValuePair<string, string>>();
        private SetupStatus latest;

        public void Report(SetupStatus status)
        {
            if (status == null) return;
            lock (sync)
            {
                latest = status;
                if (status.Item != null && status.Item.Id != null)
                {
                    if (!items.ContainsKey(status.Item.Id)) order.Add(status.Item.Id);
                    items[status.Item.Id] = status.Item;
                }
                if (status.LogLine == null) return;
                foreach (string line in status.LogLine.Split('\n'))
                    lines.Enqueue(new KeyValuePair<string, string>(status.StageId, line.TrimEnd('\r')));
                while (lines.Count > MaximumWaiting) lines.Dequeue();
            }
        }

        public Batch Take(bool everything)
        {
            lock (sync)
            {
                Batch batch = new Batch { Latest = latest, Items = order.Select(id => items[id]).ToList(), Lines = new List<KeyValuePair<string, string>>() };
                latest = null; items.Clear(); order.Clear();
                while (lines.Count > 0 && (everything || batch.Lines.Count < LinesPerRepaint)) batch.Lines.Add(lines.Dequeue());
                return batch;
            }
        }
    }

    // Pretends to install for --ui-demo. It reads the real download plan, and never writes, downloads or starts anything.
    internal sealed class DemoRunner : IInstallRunner
    {
        private readonly RuntimeManifest runtime;
        private readonly ModelSelection models;
        private readonly Random random = new Random(5);
        private readonly double pace;
        private bool failOnce;

        public DemoRunner(RuntimeManifest runtime, ModelSelection models, bool fail, double pace)
        {
            this.runtime = runtime; this.models = models; failOnce = fail; this.pace = pace;
        }

        public IList<ItemProgress> Plan(InstallOptions options)
        {
            // Without a model folder the engine has nothing on disk to look at.
            return new OnlineInstallEngine(runtime, models, delegate { return null; })
                .PlanItems(new InstallOptions { Version = options.Version, OptionalModelKeys = options.OptionalModelKeys });
        }

        public void Check(InstallOptions options)
        {
            string overlap = Preflight.Overlap(options);
            if (overlap != null) throw new PreflightException(overlap);
        }

        public Task Run(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken token)
        {
            return Task.Run(async delegate
            {
                IList<StageInfo> stages = OnlineInstallEngine.Stages;
                List<ItemProgress> plan = Plan(options).ToList();
                List<ItemProgress> files = plan.Where(i => i.Kind != "runtime").ToList();
                long total = files.Sum(i => i.TotalBytes);
                Action<string, int, int, string, ItemProgress, double, string> send =
                    delegate(string stage, int percent, int stagePercent, string message, ItemProgress item, double speed, string line)
                    {
                        long done = files.Sum(i => i.ReceivedBytes);
                        progress.Report(new SetupStatus {
                            StageId = stage, Percent = percent, StagePercent = stagePercent, Message = message,
                            Item = item == null ? null : Copy(item), BytesPerSecond = speed, DownloadedBytes = done, DownloadTotalBytes = total,
                            EtaSeconds = stage == "downloads" && speed > 0 ? (long)((total - done) / speed) : -1, LogLine = line
                        });
                    };

                string[] wheels = { "onnxruntime-gpu 1.23.2", "opencv-python 4.12.0", "scipy 1.16.3", "scikit-image 0.25.2", "fastapi 0.121.0" };
                int[] starts = { 0, 44, 47, 51, 73, 85, 91, 94, 99 };
                for (int index = 0; index < stages.Count; index++)
                {
                    string id = stages[index].Id, title = stages[index].Title;
                    int from = starts[index], to = index + 1 < starts.Length ? starts[index + 1] : 100;
                    send(id, from, -1, title, null, 0, id == "downloads" ? "Downloading runtime tools and selected AI models..." : title + "...");
                    if (id == "downloads") { await Downloads(files, total, from, to, send, token); continue; }
                    List<ItemProgress> packages = plan.Where(i => i.Kind == "runtime" && i.Id.StartsWith(id + "/", StringComparison.Ordinal)).ToList();
                    if (id == "libraries")
                        packages = wheels.Select(w => new ItemProgress { Id = "libraries/" + w.Split(' ')[0], DisplayName = w.Split(' ')[0], Kind = "runtime", TotalBytes = 40000000 + random.Next(190000000) }).ToList();
                    foreach (ItemProgress item in packages)
                    {
                        if (item.DisplayName == "PyTorch") item.TotalBytes = 2577000000;
                        item.State = ItemState.Downloading;
                        send(id, from, -1, title + " - receiving data (PC network speed)", item, 0, "Downloading " + item.DisplayName.ToLowerInvariant()
                            + (item.TotalBytes > 0 ? " (" + OnlineInstallEngine.FormatBytes(item.TotalBytes).Replace(" ", "") + ")" : ""));
                    }
                    int steps = id == "pytorch" ? 50 : id == "verify" ? 30 : 14;
                    for (int step = 1; step <= steps; step++)
                    {
                        await Task.Delay((int)(110 / pace), token);
                        int percent = from + (to - from) * step / steps;
                        double speed = packages.Count > 0 ? 36e6 + 9e6 * Math.Sin(step / 5.0) + random.Next(6000000) : 0;
                        if (id == "verify" && step % 3 == 0)
                            send(id, percent, 100 * step / steps, "Checking SHA-256 for " + files[step / 3 % files.Count].DisplayName, null, 0,
                                "Verified " + files[step / 3 % files.Count].DisplayName + " (SHA-256 ok)");
                        else send(id, percent, id == "verify" ? 100 * step / steps : -1, title, null, speed, null);
                        if (id == "pytorch" && step == 34 && failOnce)
                        {
                            failOnce = false;
                            string reason = "Runtime installation step failed (exit code 2): error: Failed to download `torch==2.13.0+cu126`. Caused by: error sending request for url (https://download.pytorch.org/whl/cu126/torch-2.13.0). Caused by: operation timed out";
                            packages[0].State = ItemState.Failed; packages[0].Error = reason;
                            send(id, percent, -1, title, packages[0], 0, "error: Failed to download `torch==2.13.0+cu126`");
                            send(id, percent, -1, title, null, 0, "  Caused by: error sending request for url (https://download.pytorch.org/whl/cu126/torch-2.13.0)");
                            send(id, percent, -1, title, null, 0, "  Caused by: operation timed out");
                            send(id, percent, -1, title, null, 0, "Setup failed. " + reason);
                            throw new IOException(reason);
                        }
                    }
                    foreach (ItemProgress item in packages)
                    {
                        item.State = ItemState.Done; item.ReceivedBytes = item.TotalBytes;
                        send(id, to, 100, title, item, 0, " + " + item.DisplayName.ToLowerInvariant());
                    }
                }
                send("cleanup", 100, 100, "Recast is installed and ready.", null, 0, "Recast v" + options.Version + " is installed and ready.");
            }, token);
        }

        private async Task Downloads(List<ItemProgress> files, long total, int from, int to,
            Action<string, int, int, string, ItemProgress, double, string> send, CancellationToken token)
        {
            const double Tick = 0.1;
            double time = 0;
            ItemProgress skipped = files[files.Count / 2];
            skipped.State = ItemState.Skipped; skipped.ReceivedBytes = skipped.TotalBytes;
            send("downloads", from, 0, skipped.DisplayName + " - Skipped", skipped, 0, skipped.DisplayName + " - Skipped");
            while (files.Any(i => i.State != ItemState.Done && i.State != ItemState.Skipped))
            {
                await Task.Delay((int)(Tick * 1000), token);
                time += Tick;
                foreach (ItemProgress item in files.Where(i => i.State == ItemState.Verifying).ToList())
                {
                    if (random.Next(5) != 0) continue;
                    item.State = ItemState.Done;
                    send("downloads", from, -1, item.DisplayName + " - Done", item, 0, item.DisplayName + " - Done");
                }
                foreach (ItemProgress item in files.Where(i => i.State == ItemState.Queued)
                    .Take(4 - files.Count(i => i.State == ItemState.Downloading)).ToList())
                {
                    item.State = ItemState.Downloading;
                    send("downloads", from, -1, "Downloading " + item.DisplayName, item, 0, "Downloading " + item.DisplayName);
                }
                List<ItemProgress> active = files.Where(i => i.State == ItemState.Downloading).ToList();
                double speed = Math.Max(2e6, (43e6 + 13e6 * Math.Sin(time * 0.9) + 6e6 * Math.Sin(time * 2.7) + random.Next(5000000)) * Math.Min(1, 0.25 + time / 2));
                double weight = active.Sum(i => 1 + (i.TotalBytes % 7) / 5.0);
                foreach (ItemProgress item in active)
                {
                    item.BytesPerSecond = speed * (1 + (item.TotalBytes % 7) / 5.0) / weight;
                    item.ReceivedBytes = Math.Min(item.TotalBytes, item.ReceivedBytes + (long)(item.BytesPerSecond * Tick * 4 * pace));
                    bool finished = item.ReceivedBytes == item.TotalBytes;
                    if (finished) { item.State = ItemState.Verifying; item.BytesPerSecond = 0; }
                    int part = (int)(100 * files.Sum(i => i.ReceivedBytes) / total);
                    send("downloads", from + (to - from) * part / 100, part, (finished ? "Checking SHA-256 for " : "Downloading ") + item.DisplayName,
                        item, speed, finished ? "Checking SHA-256 for " + item.DisplayName : null);
                }
            }
        }

        private static ItemProgress Copy(ItemProgress item)
        {
            return new ItemProgress {
                Id = item.Id, DisplayName = item.DisplayName, Kind = item.Kind, ReceivedBytes = item.ReceivedBytes,
                TotalBytes = item.TotalBytes, BytesPerSecond = item.BytesPerSecond, State = item.State, Error = item.Error
            };
        }
    }
}
