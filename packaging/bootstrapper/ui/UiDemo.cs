using System;
using System.IO;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace RecastBootstrapper.UI
{
    // --ui-demo            the real window with a pretend install (nothing is downloaded or written)
    // --ui-demo=fail       the same, with one failure to try "Try again" on
    // --ui-shots=<folder>  plays the demo and saves a picture of every screen at 100, 150 and 200 percent, then exits
    internal static class UiDemo
    {
        public static void Shoot(SetupWindow setup, string folder)
        {
            // Off screen and without taking the focus, so it can run while someone is working.
            setup.Window.WindowStartupLocation = WindowStartupLocation.Manual;
            setup.Window.Left = setup.Window.Top = -6000;
            setup.Window.ShowActivated = setup.Window.ShowInTaskbar = false;
            setup.Window.Loaded += async delegate { await Play(setup, folder); };
        }

        private static async Task Play(SetupWindow setup, string folder)
        {
            try
            {
                Directory.CreateDirectory(folder);
                await Shots(setup, folder);
            }
            catch (Exception error) { File.WriteAllText(Path.Combine(folder, "error.txt"), error.ToString()); }
            Application.Current.Shutdown();
        }

        private static async Task Shots(SetupWindow setup, string folder)
        {
            await Task.Delay(350);
            Save(setup, folder, "00-opening", 1);
            await Task.Delay(1800);
            await Sizes(setup, folder, "01-welcome");
            setup.Show(SetupWindow.Screen.Options);
            await Sizes(setup, folder, "02-options");
            setup.DemoCustom(true);
            await Sizes(setup, folder, "03-options-extras");
            setup.DemoProblem(true);
            await Task.Delay(500);
            Save(setup, folder, "04-options-problem", 1);
            setup.DemoProblem(false);
            await Task.Delay(400);

            Task run = setup.InstallAsync();
            while (setup.Percent < 22) await Task.Delay(50);
            await Sizes(setup, folder, "05-installing");
            setup.DemoCancelDialog(true);
            await Task.Delay(200);
            Save(setup, folder, "06-cancel", 1);
            setup.DemoCancelDialog(false);
            while (setup.Percent < 63) await Task.Delay(50);
            Save(setup, folder, "07-installing-pytorch", 1);
            await run;
            await Task.Delay(1100);
            await Sizes(setup, folder, "08-error");
            run = setup.InstallAsync();
            while (setup.Percent < 90) await Task.Delay(50);
            Save(setup, folder, "09-installing-late", 1);
            await run;
            await Task.Delay(1300);
            await Sizes(setup, folder, "10-finished");
        }

        // A 1920x1080 screen leaves 1280x680 units at 150 percent and 960x500 at 200; the last is the smallest window allowed.
        private static async Task Sizes(SetupWindow setup, string folder, string name)
        {
            double width = setup.Window.Width, height = setup.Window.Height;
            await Task.Delay(750);
            Save(setup, folder, name + "@100", 1);
            await Resize(setup, 1120, 680);
            Save(setup, folder, name + "@150", 1.5);
            await Resize(setup, 936, 500);
            Save(setup, folder, name + "@200", 2);
            await Resize(setup, 760, 480);
            Save(setup, folder, name + "@small", 1);
            if (setup.Current == SetupWindow.Screen.Installing)
            {
                setup.DemoTerminal(true);
                await Task.Delay(300);
                Save(setup, folder, name + "@small-terminal", 1);
                setup.DemoTerminal(false);
            }
            await Resize(setup, width, height);
        }

        private static async Task Resize(SetupWindow setup, double width, double height)
        {
            setup.Window.Width = width; setup.Window.Height = height;
            await Task.Delay(200);
        }

        private static void Save(SetupWindow setup, string folder, string name, double scale)
        {
            FrameworkElement root = (FrameworkElement)setup.Window.Content;
            RenderTargetBitmap picture = new RenderTargetBitmap((int)(root.ActualWidth * scale), (int)(root.ActualHeight * scale),
                96 * scale, 96 * scale, PixelFormats.Pbgra32);
            picture.Render(root);
            PngBitmapEncoder encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(picture));
            using (FileStream output = File.Create(Path.Combine(folder, name + ".png"))) encoder.Save(output);
        }
    }
}
