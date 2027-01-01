using System;
using System.ComponentModel;
using System.Windows.Media;

namespace RecastBootstrapper.UI
{
    public abstract class Row : INotifyPropertyChanged
    {
        public event PropertyChangedEventHandler PropertyChanged;

        // One notification for the whole row: it always changes as a unit.
        protected void Changed()
        {
            PropertyChangedEventHandler handler = PropertyChanged;
            if (handler != null) handler(this, new PropertyChangedEventArgs(String.Empty));
        }

        internal static readonly Brush Ink = Palette.Brush(Palette.Ink), Ink2 = Palette.Brush(Palette.Ink2), Ink3 = Palette.Brush(Palette.Ink3),
            Accent = Palette.Brush(Palette.Accent), Ok = Palette.Brush(Palette.Ok), Warn = Palette.Brush(Palette.Warn),
            Bad = Palette.Brush(Palette.Bad), Hot = Palette.Brush(Palette.Hot), Dark = Palette.Brush(Palette.Hex(0x0C1030)), Clear = Brushes.Transparent;
        internal static readonly FontFamily Symbols = new FontFamily("Segoe Fluent Icons, Segoe MDL2 Assets");
        internal static readonly FontFamily Text = new FontFamily("Bahnschrift, Segoe UI");
    }

    public sealed class DownloadRow : Row
    {
        internal ItemProgress Item;
        public DownloadRow(ItemProgress item) { Item = item; }
        internal void Update(ItemProgress item) { Item = item; Changed(); }

        internal bool Active { get { return Item.State == ItemState.Downloading || Item.State == ItemState.Verifying; } }
        internal bool Finished { get { return Item.State == ItemState.Done || Item.State == ItemState.Skipped; } }
        internal int Rank { get { return Item.State == ItemState.Failed ? 0 : Active ? 1 : Finished ? 3 : 2; } }
        // pip wheels announce a size but no byte count, so their bar only says "working".
        internal bool Known { get { return Item.TotalBytes > 0 && (Item.Kind != "runtime" || Item.ReceivedBytes > 0); } }

        public string Name { get { return Item.DisplayName; } }
        public bool Busy { get { return Item.State == ItemState.Verifying || (Item.State == ItemState.Downloading && !Known); } }
        public double Part
        {
            get
            {
                if (Finished) return 1;
                return Known ? Math.Min(1, (double)Item.ReceivedBytes / Item.TotalBytes) : 0;
            }
        }
        public string Speed { get { return Item.State == ItemState.Downloading && Item.BytesPerSecond > 0 ? Units.Speed(Item.BytesPerSecond) + "   " : ""; } }
        public string Detail
        {
            get
            {
                string size = Item.TotalBytes > 0 ? Units.Size(Item.TotalBytes) : "";
                switch (Item.State)
                {
                    case ItemState.Queued: return size == "" ? "Waiting" : size;
                    case ItemState.Downloading: return Known ? Units.Pair(Item.ReceivedBytes, Item.TotalBytes) : Join(size, "downloading");
                    case ItemState.Verifying: return Join(size, Item.Kind == "runtime" ? "installing" : "checking");
                    case ItemState.Done: return Join(size, Item.Kind == "runtime" ? "installed" : "verified");
                    case ItemState.Skipped: return Join(size, "already here");
                    default: return "failed";
                }
            }
        }
        private static string Join(string size, string text) { return size == "" ? text : size + ", " + text; }
        public string Glyph
        {
            get
            {
                switch (Item.State)
                {
                    case ItemState.Downloading: return "\uE896";
                    case ItemState.Verifying: return "\uE72C";
                    case ItemState.Done: case ItemState.Skipped: return "\uE73E";
                    case ItemState.Failed: return "\uE711";
                    default: return "\uE823";
                }
            }
        }
        public Brush StateBrush { get { return Item.State == ItemState.Failed ? Bad : Finished ? Ok : Active ? Accent : Ink3; } }
        public Brush NameBrush { get { return Active || Item.State == ItemState.Failed ? Ink : Ink2; } }
        public Color Tone { get { return Item.State == ItemState.Failed ? Palette.Bad : Finished ? Palette.Alpha(Palette.Ok, 0.75) : Palette.Accent; } }
    }

    public sealed class StageRow : Row
    {
        internal enum Phase { Waiting, Active, Done, Failed }
        internal readonly string Id;
        internal Phase State;
        internal int Percent = -1;
        private readonly int number;

        internal StageRow(StageInfo stage, int number) { Id = stage.Id; Title = stage.Title; this.number = number; }
        internal void Set(Phase state, int percent)
        {
            if (state == State && percent == Percent) return;
            State = state; Percent = percent; Changed();
        }

        public string Title { get; private set; }
        public bool Busy { get { return State == Phase.Active && Percent < 0; } }
        public double Part { get { return State == Phase.Done ? 1 : State == Phase.Active ? Math.Max(0, Percent) / 100.0 : 0; } }
        public Color Tone { get { return State == Phase.Done ? Palette.Alpha(Palette.Ok, 0.75) : Palette.Accent; } }
        public string Glyph { get { return State == Phase.Done ? "\uE73E" : State == Phase.Failed ? "\uE711" : number.ToString(); } }
        public FontFamily GlyphFont { get { return State == Phase.Done || State == Phase.Failed ? Symbols : Text; } }
        public Brush GlyphBrush { get { return State == Phase.Waiting ? Ink3 : Dark; } }
        public Brush Fill { get { return State == Phase.Done ? Ok : State == Phase.Failed ? Bad : State == Phase.Active ? Accent : Clear; } }
        public Brush Edge { get { return State == Phase.Waiting ? Ink3 : Fill; } }
        public Brush TitleBrush { get { return State == Phase.Active || State == Phase.Failed ? Ink : State == Phase.Done ? Ink2 : Ink3; } }
    }

    public sealed class TerminalLine
    {
        public string Text { get; private set; }
        public Brush Brush { get; private set; }

        private TerminalLine(string text, Brush brush) { Text = text; Brush = brush; }
        public static TerminalLine Stage(string title) { return new TerminalLine("\u2500\u2500 " + title + " " + new string('\u2500', Math.Max(2, 44 - title.Length)), Row.Accent); }

        public static TerminalLine From(string raw)
        {
            string text = System.Text.RegularExpressions.Regex.Replace(raw, @"\x1B\[[0-9;?]*[ -/]*[@-~]", "").Replace("\t", "    ");
            return new TerminalLine(text, Tone(text));
        }

        private static Brush Tone(string text)
        {
            string line = text.TrimStart();
            if (Starts(line, "error") || Starts(line, "caused by") || Starts(line, "fatal") || Starts(line, "Traceback") || Starts(line, "Setup failed")
                || line.EndsWith("- Failed", StringComparison.Ordinal) || line.IndexOf("Error:", StringComparison.Ordinal) >= 0) return Row.Bad;
            if (Starts(line, "warn") || Starts(line, "Retry") || line.IndexOf("retrying", StringComparison.OrdinalIgnoreCase) >= 0
                || Starts(line, "Setup cancelled")) return Row.Warn;
            if (Starts(line, "+ ") || Starts(line, "Verified") || Starts(line, "Installed") || line.EndsWith("- Done", StringComparison.Ordinal)
                || line.EndsWith("- Skipped", StringComparison.Ordinal) || line.EndsWith("installed and ready.", StringComparison.Ordinal)) return Row.Ok;
            if (Starts(line, "Downloading") || Starts(line, "Fetching")) return Row.Ink;
            return Row.Ink2;
        }

        private static bool Starts(string text, string start) { return text.StartsWith(start, StringComparison.OrdinalIgnoreCase); }
    }
}
