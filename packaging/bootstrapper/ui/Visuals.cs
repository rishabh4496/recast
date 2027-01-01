using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;

// Custom-drawn pieces of the setup window. Public because XamlReader only creates public types.
namespace RecastBootstrapper.UI
{
    public static class Palette
    {
        public static readonly Color Ink = Hex(0xEEF0FF);
        public static readonly Color Ink2 = Hex(0xB3B8DC);
        public static readonly Color Ink3 = Hex(0x8F95C0);
        public static readonly Color Void = Hex(0x0B0C1A);
        public static readonly Color Accent = Hex(0x8EA6FF);
        public static readonly Color AccentBright = Hex(0xDCE4FF);
        public static readonly Color AccentDeep = Hex(0x4A5FD8);
        public static readonly Color Hot = Hex(0xFF8B6B);
        public static readonly Color Ok = Hex(0x7FE3B0);
        public static readonly Color Warn = Hex(0xFFCB7D);
        public static readonly Color Bad = Hex(0xFF8A98);

        public static Color Hex(int rgb)
        {
            return Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb);
        }

        public static Color Alpha(Color color, double alpha)
        {
            return Color.FromArgb((byte)Math.Max(0, Math.Min(255, alpha * 255)), color.R, color.G, color.B);
        }

        public static Color Mix(Color a, Color b, double t)
        {
            t = Math.Max(0, Math.Min(1, t));
            return Color.FromArgb((byte)(a.A + (b.A - a.A) * t), (byte)(a.R + (b.R - a.R) * t),
                (byte)(a.G + (b.G - a.G) * t), (byte)(a.B + (b.B - a.B) * t));
        }

        public static SolidColorBrush Brush(Color color)
        {
            SolidColorBrush brush = new SolidColorBrush(color);
            brush.Freeze();
            return brush;
        }

        public static Pen Pen(Color color, double width)
        {
            Pen pen = new Pen(Brush(color), width);
            pen.StartLineCap = pen.EndLineCap = PenLineCap.Round;
            pen.LineJoin = PenLineJoin.Round;
            pen.Freeze();
            return pen;
        }
    }

    public static class Motion
    {
        // Windows' "animation effects" switch, and software rendering (remote desktop, virtual machines).
        public static readonly bool Reduced = !SystemParameters.ClientAreaAnimation || (RenderCapability.Tier >> 16) == 0;

        public static void To(UIElement target, DependencyProperty property, double value, int milliseconds)
        {
            if (Reduced || milliseconds <= 0)
            {
                target.BeginAnimation(property, null);
                target.SetValue(property, value);
                return;
            }
            target.BeginAnimation(property, Ease(value, milliseconds));
        }

        public static void To(Animatable target, DependencyProperty property, double value, int milliseconds)
        {
            if (Reduced || milliseconds <= 0)
            {
                target.BeginAnimation(property, null);
                target.SetValue(property, value);
                return;
            }
            target.BeginAnimation(property, Ease(value, milliseconds));
        }

        // For things that change all through the install: 15 frames a second are enough there.
        public static void Slow(UIElement target, DependencyProperty property, double value, int milliseconds)
        {
            if (Reduced) { To(target, property, value, 0); return; }
            DoubleAnimation animation = Ease(value, milliseconds);
            Timeline.SetDesiredFrameRate(animation, 15);
            target.BeginAnimation(property, animation);
        }

        public static DoubleAnimation Ease(double value, int milliseconds)
        {
            DoubleAnimation animation = new DoubleAnimation(value, TimeSpan.FromMilliseconds(milliseconds));
            animation.EasingFunction = new CubicEase { EasingMode = EasingMode.EaseInOut };
            return animation;
        }

        public static DoubleAnimation Loop(double from, double to, double seconds, bool reverse)
        {
            DoubleAnimation animation = new DoubleAnimation(from, to, TimeSpan.FromSeconds(seconds));
            animation.RepeatBehavior = RepeatBehavior.Forever;
            animation.AutoReverse = reverse;
            if (reverse) animation.EasingFunction = new SineEase { EasingMode = EasingMode.EaseInOut };
            Timeline.SetDesiredFrameRate(animation, 30);
            return animation;
        }
    }

    // One Recast mask as a triangle mesh: facets are shaded once, then revealed from the chin up.
    internal sealed class MaskMesh
    {
        internal sealed class Facet
        {
            public StreamGeometry Shape;
            public Color Tone;
            public double Threshold;
            public Vector Away;
        }

        public readonly List<Facet> Facets = new List<Facet>();
        public readonly List<Point> Points = new List<Point>();
        public readonly StreamGeometry Edges = new StreamGeometry();
        public readonly Geometry Outline;
        public readonly Geometry Eyes;
        public readonly Geometry Smile;

        public MaskMesh(int seed, Color deep, Color mid, Color bright)
        {
            Outline = Geometry.Parse("M-92,-80 C-92,-116 92,-116 92,-80 L92,26 C92,92 45,134 0,140 C-45,134 -92,92 -92,26 Z");
            Smile = Geometry.Parse("M-30,48 Q0,72 30,48");
            GeometryGroup eyes = new GeometryGroup();
            eyes.Children.Add(new EllipseGeometry(new Point(-32, -18), 18, 12));
            eyes.Children.Add(new EllipseGeometry(new Point(32, -18), 18, 12));
            Eyes = eyes;
            Outline.Freeze(); Smile.Freeze(); Eyes.Freeze();

            Random random = new Random(seed);
            PathGeometry path = PathGeometry.CreateFromGeometry(Outline);
            for (int i = 0; i < 34; i++)
            {
                Point at, tangent;
                path.GetPointAtFractionLength(i / 34.0, out at, out tangent);
                Points.Add(at);
            }
            foreach (double x in new double[] { -32, 32 })
                for (int i = 0; i < 9; i++)
                {
                    double angle = i * Math.PI * 2 / 9 + 0.2;
                    Points.Add(new Point(x + Math.Cos(angle) * 20, -18 + Math.Sin(angle) * 13.5));
                }
            for (int row = 0; row < 13; row++)
                for (int column = 0; column < 11; column++)
                {
                    Point at = new Point(-100 + column * 20 + (row % 2) * 10 + random.NextDouble() * 7 - 3.5,
                        -112 + row * 20 + random.NextDouble() * 7 - 3.5);
                    if (!Outline.FillContains(at) || Points.Any(p => (p - at).Length < 11)) continue;
                    if (Points.Skip(34).Take(18).Any(p => (p - at).Length < 8) || Eyes.FillContains(at)) continue;
                    Points.Add(at);
                }

            List<int[]> triangles = Delaunay(Points).Where(t =>
            {
                Point c = Center(Points[t[0]], Points[t[1]], Points[t[2]]);
                return Outline.FillContains(c) && !Eyes.FillContains(c);
            }).ToList();

            double[] light = triangles.Select(t => Light(Points[t[0]], Points[t[1]], Points[t[2]])).ToArray();
            double low = light.Min(), high = light.Max();
            HashSet<long> drawn = new HashSet<long>();
            using (StreamGeometryContext lines = Edges.Open())
            {
                for (int n = 0; n < triangles.Count; n++)
                {
                    int[] t = triangles[n];
                    Point a = Points[t[0]], b = Points[t[1]], c = Points[t[2]];
                    Point center = Center(a, b, c);
                    StreamGeometry shape = new StreamGeometry();
                    using (StreamGeometryContext draw = shape.Open())
                    {
                        draw.BeginFigure(a, true, true);
                        draw.LineTo(b, true, true);
                        draw.LineTo(c, true, true);
                    }
                    shape.Freeze();
                    double tone = (light[n] - low) / (high - low);
                    Vector away = new Vector(center.X, center.Y - 10);
                    if (away.Length > 0.1) away.Normalize();
                    Facets.Add(new Facet {
                        Shape = shape,
                        Tone = tone < 0.5 ? Palette.Mix(deep, mid, tone * 2) : Palette.Mix(mid, bright, tone * 2 - 1),
                        Threshold = (140 - center.Y) / 250 * 0.86 + random.NextDouble() * 0.14,
                        Away = away * (30 + random.NextDouble() * 110)
                    });
                    for (int side = 0; side < 3; side++)
                    {
                        int from = Math.Min(t[side], t[(side + 1) % 3]), to = Math.Max(t[side], t[(side + 1) % 3]);
                        if (!drawn.Add(from * 1000L + to)) continue;
                        lines.BeginFigure(Points[from], false, false);
                        lines.LineTo(Points[to], true, true);
                    }
                }
            }
            Edges.Freeze();
        }

        private static Point Center(Point a, Point b, Point c)
        {
            return new Point((a.X + b.X + c.X) / 3, (a.Y + b.Y + c.Y) / 3);
        }

        private static double Depth(Point p)
        {
            double dome = 85 * Math.Sqrt(Math.Max(0, 1 - Math.Pow(p.X / 108, 2) * 0.85 - Math.Pow((p.Y - 5) / 165, 2) * 0.7));
            double nose = 30 * Math.Exp(-Math.Pow(p.X / 15, 2)) * Math.Exp(-Math.Pow((p.Y - 12) / 22, 2));
            double brow = 10 * Math.Exp(-Math.Pow((p.Y + 44) / 13, 2));
            double chin = 12 * Math.Exp(-Math.Pow(p.X / 26, 2) - Math.Pow((p.Y - 104) / 20, 2));
            return dome + nose + brow + chin;
        }

        private static double Light(Point a, Point b, Point c)
        {
            double ux = b.X - a.X, uy = b.Y - a.Y, uz = Depth(b) - Depth(a);
            double vx = c.X - a.X, vy = c.Y - a.Y, vz = Depth(c) - Depth(a);
            double nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
            if (nz < 0) { nx = -nx; ny = -ny; nz = -nz; }
            double length = Math.Sqrt(nx * nx + ny * ny + nz * nz);
            return length < 1e-6 ? 0 : (nx * -0.48 + ny * -0.58 + nz * 0.66) / length;
        }

        // Bowyer-Watson; about a hundred points, so the simple form is plenty fast.
        private static List<int[]> Delaunay(List<Point> source)
        {
            List<Point> points = new List<Point>(source);
            int count = points.Count;
            points.Add(new Point(-2000, -2000)); points.Add(new Point(2000, -2000)); points.Add(new Point(0, 3000));
            List<int[]> triangles = new List<int[]> { new int[] { count, count + 1, count + 2 } };
            for (int index = 0; index < count; index++)
            {
                List<int[]> bad = triangles.Where(t => InCircle(points[t[0]], points[t[1]], points[t[2]], points[index])).ToList();
                Dictionary<long, int[]> border = new Dictionary<long, int[]>();
                foreach (int[] t in bad)
                    for (int side = 0; side < 3; side++)
                    {
                        int a = t[side], b = t[(side + 1) % 3];
                        long key = Math.Min(a, b) * 100000L + Math.Max(a, b);
                        if (border.ContainsKey(key)) border.Remove(key); else border.Add(key, new int[] { a, b });
                    }
                triangles.RemoveAll(bad.Contains);
                foreach (int[] edge in border.Values) triangles.Add(new int[] { edge[0], edge[1], index });
            }
            return triangles.Where(t => t.All(i => i < count)).ToList();
        }

        private static bool InCircle(Point a, Point b, Point c, Point p)
        {
            double ax = a.X - p.X, ay = a.Y - p.Y, bx = b.X - p.X, by = b.Y - p.Y, cx = c.X - p.X, cy = c.Y - p.Y;
            double det = (ax * ax + ay * ay) * (bx * cy - cx * by) - (bx * bx + by * by) * (ax * cy - cx * ay)
                + (cx * cx + cy * cy) * (ax * by - bx * ay);
            double turn = (b.X - a.X) * (c.Y - a.Y) - (c.X - a.X) * (b.Y - a.Y);
            return turn > 0 ? det > 0 : det < 0;
        }
    }

    // The Recast logo as two meshes. Build 0 = bare wireframe, 1 = finished mask; Scatter pulls the facets apart.
    public sealed class MaskView : FrameworkElement
    {
        private const double Box = 320;
        private static readonly MaskMesh Front = new MaskMesh(11, Palette.Hex(0x3C4FC4), Palette.Hex(0x7F97F8), Palette.Hex(0xE3E9FF));
        private static readonly MaskMesh Back = new MaskMesh(29, Palette.Hex(0x9C3A30), Palette.Hex(0xF27154), Palette.Hex(0xFFD8C8));
        internal static readonly Transform FrontPlace = Place(216, 232, -8, 1);
        internal static readonly Transform BackPlace = Place(290, 274, 9, 0.94);

        public static readonly DependencyProperty BuildProperty = DependencyProperty.Register("Build", typeof(double), typeof(MaskView),
            new FrameworkPropertyMetadata(1.0, FrameworkPropertyMetadataOptions.AffectsRender));
        public static readonly DependencyProperty ScatterProperty = DependencyProperty.Register("Scatter", typeof(double), typeof(MaskView),
            new FrameworkPropertyMetadata(0.0, FrameworkPropertyMetadataOptions.AffectsRender));
        public static readonly DependencyProperty LineWidthProperty = DependencyProperty.Register("LineWidth", typeof(double), typeof(MaskView),
            new FrameworkPropertyMetadata(1.0, FrameworkPropertyMetadataOptions.AffectsRender));

        public double Build { get { return (double)GetValue(BuildProperty); } set { SetValue(BuildProperty, value); } }
        public double Scatter { get { return (double)GetValue(ScatterProperty); } set { SetValue(ScatterProperty, value); } }
        public double LineWidth { get { return (double)GetValue(LineWidthProperty); } set { SetValue(LineWidthProperty, value); } }

        private static Transform Place(double x, double y, double angle, double scale)
        {
            TransformGroup group = new TransformGroup();
            group.Children.Add(new ScaleTransform(scale, scale));
            group.Children.Add(new RotateTransform(angle));
            group.Children.Add(new TranslateTransform(x - 90, y - 104));
            group.Freeze();
            return group;
        }

        internal static Transform Fit(Size size)
        {
            double scale = Math.Min(size.Width, size.Height) / Box;
            return new ScaleTransform(scale, scale);
        }

        internal static Geometry Silhouette()
        {
            Geometry front = Front.Outline.Clone(); front.Transform = FrontPlace;
            Geometry back = Back.Outline.Clone(); back.Transform = BackPlace;
            Geometry both = Geometry.Combine(front, back, GeometryCombineMode.Union, null);
            both.Freeze();
            return both;
        }

        protected override void OnRender(DrawingContext dc)
        {
            if (ActualWidth < 4 || ActualHeight < 4) return;
            dc.PushTransform(Fit(RenderSize));
            dc.PushTransform(BackPlace);
            Draw(dc, Back, Palette.Hot, 0.8);
            dc.Pop();
            dc.PushTransform(FrontPlace);
            Draw(dc, Front, Palette.Accent, 1);
            dc.Pop();
            dc.Pop();
        }

        private void Draw(DrawingContext dc, MaskMesh mesh, Color line, double strength)
        {
            double build = Build, scatter = Scatter, width = LineWidth;
            double solid = Math.Max(0, Math.Min(1, (build - 0.9) * 10)) * (1 - Math.Min(1, scatter * 6));
            double wire = 1 - Math.Min(1, scatter * 1.4);

            if (wire > 0)
            {
                // The body hides the mask behind it, so the two wireframes do not tangle.
                dc.DrawGeometry(Palette.Brush(Palette.Alpha(Palette.Hex(0x12142C), 0.9 * wire)),
                    Palette.Pen(Palette.Alpha(line, 0.85 * wire * strength), 1.6 * width), mesh.Outline);
                if (solid < 1)
                    dc.DrawGeometry(null, Palette.Pen(Palette.Alpha(line, 0.38 * wire * strength), 0.7 * width), mesh.Edges);
            }

            const double Window = 0.1;
            foreach (MaskMesh.Facet facet in mesh.Facets)
            {
                double alpha = Math.Min(1, (build * (1 + Window) - facet.Threshold) / Window);
                if (alpha <= 0) continue;
                Color tone = Palette.Mix(Colors.White, facet.Tone, 0.15 + alpha * 0.85);
                Brush fill = Palette.Brush(Palette.Alpha(tone, alpha * (1 - scatter * 0.75)));
                if (scatter > 0.001)
                {
                    dc.PushTransform(new TranslateTransform(facet.Away.X * scatter, facet.Away.Y * scatter));
                    dc.DrawGeometry(fill, null, facet.Shape);
                    dc.Pop();
                }
                else dc.DrawGeometry(fill, null, facet.Shape);
            }

            if (wire > 0 && solid < 1)
            {
                Brush dot = Palette.Brush(Palette.Alpha(Palette.Mix(line, Colors.White, 0.35), 0.9 * wire * (1 - solid) * strength));
                double radius = 1.5 * Math.Min(1.6, width);
                foreach (Point point in mesh.Points)
                    if ((140 - point.Y) / 250 > build) dc.DrawEllipse(dot, null, point, radius, radius);
            }

            Color ink = Palette.Hex(0x0E1024);
            dc.DrawGeometry(Palette.Brush(Palette.Alpha(ink, 0.95 * wire)),
                Palette.Pen(Palette.Alpha(line, 0.8 * wire * (1 - solid)), 1.2 * width), mesh.Eyes);
            dc.DrawGeometry(null, Palette.Pen(Palette.Mix(Palette.Alpha(line, 0.8 * wire), ink, solid), 2 * width + 9 * solid), mesh.Smile);
            if (solid > 0)
                dc.DrawGeometry(null, Palette.Pen(Palette.Alpha(Palette.Hex(0x0E1024), solid), 7), mesh.Outline);
        }
    }

    // A scanning light that stays inside the masks. Kept apart from MaskView so the mesh is not redrawn for it.
    public sealed class MaskScan : FrameworkElement
    {
        private static readonly Geometry Shape = MaskView.Silhouette();
        public static readonly DependencyProperty PhaseProperty = DependencyProperty.Register("Phase", typeof(double), typeof(MaskScan),
            new FrameworkPropertyMetadata(-1.0, FrameworkPropertyMetadataOptions.AffectsRender));
        public double Phase { get { return (double)GetValue(PhaseProperty); } set { SetValue(PhaseProperty, value); } }

        public void Run(bool on)
        {
            if (on && !Motion.Reduced) BeginAnimation(PhaseProperty, Motion.Loop(-0.15, 1.2, 3.4, false));
            else { BeginAnimation(PhaseProperty, null); Phase = -1; }
        }

        protected override void OnRender(DrawingContext dc)
        {
            double phase = Phase;
            if (phase <= -0.2 || phase >= 1.2 || ActualWidth < 4) return;
            Rect bounds = Shape.Bounds;
            double y = bounds.Top + bounds.Height * phase;
            LinearGradientBrush band = new LinearGradientBrush();
            band.StartPoint = new Point(0, 0); band.EndPoint = new Point(0, 1);
            band.GradientStops.Add(new GradientStop(Palette.Alpha(Palette.Accent, 0), 0));
            band.GradientStops.Add(new GradientStop(Palette.Alpha(Palette.Accent, 0.4), 0.94));
            band.GradientStops.Add(new GradientStop(Palette.Alpha(Colors.White, 0.95), 1));
            band.Freeze();
            dc.PushTransform(MaskView.Fit(RenderSize));
            dc.PushClip(Shape);
            dc.DrawRectangle(band, null, new Rect(bounds.Left, y - 46, bounds.Width, 46));
            dc.Pop();
            dc.Pop();
        }
    }

    // A ProgressBar (so screen readers get its value) that draws itself. Set Target to move it smoothly.
    public sealed class NeonBar : ProgressBar
    {
        public static readonly DependencyProperty TargetProperty = DependencyProperty.Register("Target", typeof(double), typeof(NeonBar),
            new PropertyMetadata(0.0, OnTarget));
        public static readonly DependencyProperty ToneProperty = DependencyProperty.Register("Tone", typeof(Color), typeof(NeonBar),
            new FrameworkPropertyMetadata(Palette.Accent, FrameworkPropertyMetadataOptions.AffectsRender));
        public static readonly DependencyProperty GlowProperty = DependencyProperty.Register("Glow", typeof(bool), typeof(NeonBar),
            new FrameworkPropertyMetadata(false, FrameworkPropertyMetadataOptions.AffectsRender));
        public static readonly DependencyProperty PhaseProperty = DependencyProperty.Register("Phase", typeof(double), typeof(NeonBar),
            new FrameworkPropertyMetadata(0.0, FrameworkPropertyMetadataOptions.AffectsRender));
        private static readonly Brush Track = Palette.Brush(Palette.Alpha(Palette.Accent, 0.16));
        private bool looping;

        public NeonBar()
        {
            Minimum = 0; Maximum = 1; Template = null; Focusable = false;
            IsVisibleChanged += delegate { Loop(); };
        }

        public double Target { get { return (double)GetValue(TargetProperty); } set { SetValue(TargetProperty, value); } }
        public Color Tone { get { return (Color)GetValue(ToneProperty); } set { SetValue(ToneProperty, value); } }
        public bool Glow { get { return (bool)GetValue(GlowProperty); } set { SetValue(GlowProperty, value); } }
        public double Phase { get { return (double)GetValue(PhaseProperty); } set { SetValue(PhaseProperty, value); } }

        private static void OnTarget(DependencyObject sender, DependencyPropertyChangedEventArgs e)
        {
            NeonBar bar = (NeonBar)sender;
            double target = Math.Max(0, Math.Min(1, (double)e.NewValue));
            if (bar.IsVisible && target > bar.Value) Motion.Slow(bar, ValueProperty, target, 300);
            else Motion.To(bar, ValueProperty, target, 0);
        }

        protected override void OnPropertyChanged(DependencyPropertyChangedEventArgs e)
        {
            base.OnPropertyChanged(e);
            if (e.Property == IsIndeterminateProperty) { Loop(); InvalidateVisual(); }
            else if (e.Property == ValueProperty) InvalidateVisual();
        }

        private void Loop()
        {
            bool want = IsIndeterminate && IsVisible && !Motion.Reduced;
            if (want == looping) return;
            looping = want;
            BeginAnimation(PhaseProperty, want ? Motion.Loop(0, 1, 1.5, false) : null);
        }

        protected override void OnRender(DrawingContext dc)
        {
            double width = ActualWidth, height = ActualHeight, radius = height / 2;
            if (width < 1 || height < 1) return;
            dc.DrawRoundedRectangle(Track, null, new Rect(0, 0, width, height), radius, radius);
            Color tone = Tone;
            if (IsIndeterminate)
            {
                if (Motion.Reduced)
                {
                    dc.DrawRoundedRectangle(Palette.Brush(Palette.Alpha(tone, 0.45)), null, new Rect(0, 0, width, height), radius, radius);
                    return;
                }
                double span = Math.Max(24, width * 0.4), x = -span + (width + span) * Phase;
                LinearGradientBrush sweep = new LinearGradientBrush(Palette.Alpha(tone, 0), tone, 0);
                sweep.Freeze();
                dc.PushClip(new RectangleGeometry(new Rect(0, 0, width, height), radius, radius));
                dc.DrawRoundedRectangle(sweep, null, new Rect(x, 0, span, height), radius, radius);
                dc.Pop();
                return;
            }
            double filled = width * Value;
            if (filled < 0.5) return;
            filled = Math.Max(filled, Math.Min(width, height));
            LinearGradientBrush fill = new LinearGradientBrush();
            fill.StartPoint = new Point(0, 0); fill.EndPoint = new Point(1, 0);
            fill.GradientStops.Add(new GradientStop(Glow ? Palette.Mix(tone, Palette.AccentDeep, 0.75) : Palette.Mix(tone, Palette.Void, 0.25), 0));
            fill.GradientStops.Add(new GradientStop(tone, 0.8));
            fill.GradientStops.Add(new GradientStop(Glow && Value < 1 ? Palette.Mix(tone, Colors.White, 0.75) : tone, 1));
            fill.Freeze();
            if (Glow && Value < 1)
            {
                RadialGradientBrush halo = new RadialGradientBrush(Palette.Alpha(tone, 0.55), Palette.Alpha(tone, 0));
                halo.Freeze();
                dc.DrawEllipse(halo, null, new Point(filled - radius, radius), height * 4.5, height * 2.4);
            }
            dc.DrawRoundedRectangle(fill, null, new Rect(0, 0, filled, height), radius, radius);
        }
    }

    // Live speed over the last 45 seconds. One series, one axis; hover reads a point.
    public sealed class SpeedGraph : FrameworkElement
    {
        private const int Capacity = 90;
        private readonly List<double> samples = new List<double>();
        private double ceiling = 1e6;
        private int hover = -1;
        private static readonly Pen Line = Palette.Pen(Palette.Hot, 2);
        private static readonly Pen Grid = Palette.Pen(Palette.Alpha(Palette.Ink2, 0.16), 1);
        private static readonly Brush Ink = Palette.Brush(Palette.Ink2);
        private static readonly Brush Surface = Palette.Brush(Palette.Hex(0x15172F));
        private static readonly Brush Dot = Palette.Brush(Palette.Hot);
        private static readonly Typeface Face = new Typeface("Segoe UI");

        public SpeedGraph()
        {
            MouseMove += delegate(object sender, MouseEventArgs e)
            {
                int index = Capacity - 1 - (int)Math.Round((Right - e.GetPosition(this).X) / Step);
                hover = index >= Capacity - samples.Count && index < Capacity ? index - (Capacity - samples.Count) : -1;
                InvalidateVisual();
            };
            MouseLeave += delegate { hover = -1; InvalidateVisual(); };
        }

        private double Right { get { return ActualWidth - 7; } }
        private double Step { get { return Right / (Capacity - 1); } }

        public void Clear() { samples.Clear(); ceiling = 1e6; InvalidateVisual(); }

        public void Push(double bytesPerSecond)
        {
            samples.Add(Math.Max(0, bytesPerSecond));
            if (samples.Count > Capacity) { samples.RemoveAt(0); if (hover >= 0) hover--; }
            ceiling = Nice(Math.Max(1e6, samples.Max() * 1.08));
            InvalidateVisual();
        }

        private static double Nice(double value)
        {
            double unit = Math.Pow(10, Math.Floor(Math.Log10(value)));
            foreach (double step in new double[] { 1, 1.5, 2, 3, 4, 5, 6, 8, 10 })
                if (unit * step >= value) return unit * step;
            return value;
        }

        protected override void OnRender(DrawingContext dc)
        {
            double width = ActualWidth, height = ActualHeight;
            if (width < 20 || height < 20) return;
            dc.DrawRectangle(Brushes.Transparent, null, new Rect(0, 0, width, height)); // the whole plot takes the mouse
            double top = 16, bottom = height - 2;
            dc.DrawLine(Grid, new Point(0, top), new Point(width, top));
            dc.DrawLine(Grid, new Point(0, bottom), new Point(width, bottom));
            string caption = hover >= 0 && hover < samples.Count
                ? Units.Speed(samples[hover]) + "  ·  " + Units.Bits(samples[hover]) + ", " + ((samples.Count - 1 - hover) / 2) + " s ago"
                : Units.Speed(ceiling);
            dc.DrawText(Text(caption), new Point(0, 0));
            if (samples.Count == 0) return;

            Point[] points = new Point[samples.Count];
            for (int i = 0; i < points.Length; i++)
                points[i] = new Point(Right - (samples.Count - 1 - i) * Step, bottom - (bottom - top) * samples[i] / ceiling);
            if (points.Length > 1)
            {
                StreamGeometry area = new StreamGeometry(), line = new StreamGeometry();
                using (StreamGeometryContext a = area.Open())
                using (StreamGeometryContext l = line.Open())
                {
                    a.BeginFigure(new Point(points[0].X, bottom), true, true);
                    a.PolyLineTo(points, false, true);
                    a.LineTo(new Point(points[points.Length - 1].X, bottom), false, true);
                    l.BeginFigure(points[0], false, false);
                    l.PolyLineTo(points.Skip(1).ToArray(), true, true);
                }
                LinearGradientBrush wash = new LinearGradientBrush(Palette.Alpha(Palette.Hot, 0.34), Palette.Alpha(Palette.Hot, 0.02), 90);
                wash.Freeze();
                dc.DrawGeometry(wash, null, area);
                dc.DrawGeometry(null, Line, line);
            }
            Point mark = points[hover >= 0 && hover < points.Length ? hover : points.Length - 1];
            if (hover >= 0) dc.DrawLine(Grid, new Point(mark.X, top), new Point(mark.X, bottom));
            dc.DrawEllipse(Surface, null, mark, 6, 6);
            dc.DrawEllipse(Dot, null, mark, 4, 4);
        }

        private FormattedText Text(string value)
        {
            return new FormattedText(value, CultureInfo.InvariantCulture, FlowDirection.LeftToRight, Face, 11, Ink,
                VisualTreeHelper.GetDpi(this).PixelsPerDip);
        }
    }

    // Decimal units everywhere, so a speed in MB/s is exactly the Mbps figure divided by eight.
    public static class Units
    {
        public static string Size(long bytes)
        {
            double value = Math.Max(0, bytes);
            if (value >= 1e9) return Number(value / 1e9) + " GB";
            if (value >= 1e6) return Number(value / 1e6) + " MB";
            if (value >= 1e3) return Math.Round(value / 1e3).ToString(CultureInfo.InvariantCulture) + " KB";
            return value.ToString("0", CultureInfo.InvariantCulture) + " B";
        }

        public static string Pair(long done, long total)
        {
            if (total <= 0) return Size(done);
            double unit = total >= 1e9 ? 1e9 : 1e6;
            return Number(Math.Max(0, done) / unit, total / unit) + " / " + Number(total / unit) + (total >= 1e9 ? " GB" : " MB");
        }

        public static string Speed(double bytesPerSecond)
        {
            return bytesPerSecond >= 1e6 || bytesPerSecond <= 0 ? Number(bytesPerSecond / 1e6) + " MB/s"
                : Math.Round(bytesPerSecond / 1e3).ToString(CultureInfo.InvariantCulture) + " KB/s";
        }

        public static string Bits(double bytesPerSecond)
        {
            return Number(bytesPerSecond * 8 / 1e6) + " Mbps";
        }

        public static string Number(double value) { return Number(value, value); }

        private static string Number(double value, double scale)
        {
            string format = scale >= 100 ? "0" : scale >= 10 ? "0.0" : "0.00";
            return value.ToString(format, CultureInfo.InvariantCulture);
        }

        public static string Time(long seconds)
        {
            if (seconds < 60) return Math.Max(1, seconds) + " s";
            if (seconds < 3600) return (seconds + 30) / 60 + " min";
            return seconds / 3600 + " h " + (seconds % 3600) / 60 + " min";
        }
    }
}
