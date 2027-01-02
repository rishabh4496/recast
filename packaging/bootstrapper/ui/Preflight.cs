using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;

namespace RecastBootstrapper.UI
{
    // A problem the person can fix on the options screen; the message is shown as is.
    internal sealed class PreflightException : Exception
    {
        public PreflightException(string message) : base(message) { }
    }

    // Folder and free-space rules, without any window code. Everything here may touch slow disks: call it off the UI thread.
    internal static class Preflight
    {
        public static InstallOptions Folders(string version, string appDir, string tempRoot, string modelsDir)
        {
            if (String.IsNullOrWhiteSpace(appDir) || String.IsNullOrWhiteSpace(tempRoot) || String.IsNullOrWhiteSpace(modelsDir))
                throw new PreflightException("Choose all three folders before installing.");
            return new InstallOptions {
                Version = version,
                AppDir = FullPath(appDir, "application"), TempRoot = FullPath(tempRoot, "temporary downloads"),
                ModelsDir = FullPath(modelsDir, "model")
            };
        }

        private static string FullPath(string value, string label)
        {
            try
            {
                return PathPolicy.Folder(value);
            }
            catch (Exception)
            {
                throw new PreflightException("The " + label + " folder needs a full path, such as D:\\Recast.");
            }
        }

        // The folder rule that can be told from the paths alone, so the options screen can show it while choosing. Null = fine.
        public static string Overlap(InstallOptions options)
        {
            string staging = StagingFolder(options);
            if ((IsSameOrBelow(options.ModelsDir, options.AppDir) || IsSameOrBelow(options.AppDir, options.ModelsDir))
                && !PathPolicy.IsLegacyModels(options.AppDir, options.ModelsDir))
                return "Keep the model folder separate from the application folder so models stay in place during upgrades or removal.";
            if (IsSameOrBelow(staging, options.AppDir) || IsSameOrBelow(staging, options.ModelsDir)
                || IsSameOrBelow(options.AppDir, staging) || IsSameOrBelow(options.ModelsDir, staging))
                return "Choose a temporary downloads folder outside the application and model folders.";
            return null;
        }

        // The folder the engine fills and removes after a successful install.
        internal static string StagingFolder(InstallOptions options)
        {
            return Path.Combine(options.TempRoot, "RecastOnlineSetup-v" + options.Version);
        }

        public static void Check(InstallOptions options, ModelSelection catalog)
        {
            string overlap = Overlap(options);
            if (overlap != null) throw new PreflightException(overlap);
            foreach (DriveNeed drive in Drives(options, catalog))
            {
                if (drive.Free < 0)
                    throw new PreflightException("Could not read the free space on " + drive.Root + ". Check that the drive is connected.");
                if (drive.Free < drive.Needed)
                    throw new PreflightException(drive.Root + " needs about " + Units.Size(drive.Needed) + " free for " + drive.Uses
                        + "; it has " + Units.Size(drive.Free) + ". Choose another folder or free up space.");
            }
            try
            {
                foreach (string folder in new string[] { options.AppDir, options.TempRoot, options.ModelsDir })
                {
                    Directory.CreateDirectory(folder);
                    ProbeWritable(folder);
                }
            }
            catch (Exception error)
            {
                throw new PreflightException("One of the chosen folders cannot be written to: " + Reason(error));
            }
            PrepareStaging(StagingFolder(options));
        }

        private static void PrepareStaging(string directory)
        {
            try { OnlineInstallEngine.PrepareStaging(directory); }
            catch (Exception error)
            {
                throw new PreflightException("Could not prepare the temporary downloads folder: " + Reason(error));
            }
        }

        private static void ProbeWritable(string directory)
        {
            string probe = Path.Combine(directory, ".recast-write-check-" + Guid.NewGuid().ToString("N"));
            using (FileStream output = new FileStream(probe, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                output.WriteByte(1);
            File.Delete(probe);
        }

        public static List<DriveNeed> Drives(InstallOptions options, ModelSelection catalog)
        {
            long missing;
            return Drives(options, catalog, out missing);
        }

        public static List<DriveNeed> Drives(InstallOptions options, ModelSelection catalog, out long missing)
        {
            ModelSpace space = OnlineInstallEngine.CalculateModelSpace(options.ModelsDir, catalog,
                catalog.Select(options.OptionalModelKeys));
            missing = space.DownloadBytes;
            var drives = OnlineInstallEngine.VolumeNeeds(options.AppDir, options.TempRoot, options.ModelsDir, space.Required);
            foreach (DriveNeed drive in drives) drive.ReadSpace();
            return drives;
        }

        public static long FreeBytes(string folder)
        {
            var drive = new DriveNeed { Root = Path.GetPathRoot(Path.GetFullPath(folder)) };
            drive.ReadSpace();
            return drive.Free;
        }

        public static string LocalData(params string[] parts)
        {
            return Path.Combine(new string[] { Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) }.Concat(parts).ToArray());
        }

        public static string SavedModelPath()
        {
            return SavedModelPath(LocalData("Recast", "data"), ExistingInstall() ?? LocalData("Programs", "Recast"));
        }

        internal static string SavedModelPath(string dataDir, string appDir)
        {
            foreach (string folder in new[] { dataDir, appDir })
            {
                try
                {
                    string file = Path.Combine(folder, "models.path");
                    if (!File.Exists(file)) continue;
                    using (var reader = new StreamReader(file, Encoding.UTF8))
                    {
                        string saved = reader.ReadLine();
                        if (!String.IsNullOrWhiteSpace(saved)) return PathPolicy.Folder(saved);
                    }
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                catch (ArgumentException) { }
                catch (NotSupportedException) { }
            }
            string legacy = Path.Combine(appDir, "app", "models");
            if (ContainsModels(legacy)) return legacy;
            return Path.Combine(dataDir, "models");
        }

        private static bool ContainsModels(string folder)
        {
            try
            {
                if (!Directory.Exists(folder) || (File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0) return false;
                return Directory.EnumerateFiles(folder).Any() || Directory.EnumerateDirectories(folder).Any(ContainsModels);
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }

        // The folder of an installed Recast, or null.
        public static string ExistingInstall()
        {
            const string uninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\{B4F43AE6-7FD5-4F59-8CA8-1D91DFF19B7E}_is1";
            foreach (RegistryKey root in new RegistryKey[] { Registry.CurrentUser, Registry.LocalMachine })
            {
                try
                {
                    using (RegistryKey key = root.OpenSubKey(uninstallKey, false))
                    {
                        string location = key == null ? null : key.GetValue("InstallLocation") as string;
                        if (String.IsNullOrWhiteSpace(location)) continue;
                        string folder = PathPolicy.Folder(location);
                        if (File.Exists(Path.Combine(folder, "Recast.exe"))) return folder;
                    }
                }
                catch { }
            }
            return null;
        }

        private static bool IsSameOrBelow(string candidate, string root)
        {
            char[] slashes = new char[] { Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar };
            string fullCandidate = candidate.TrimEnd(slashes), fullRoot = root.TrimEnd(slashes);
            return String.Equals(fullCandidate, fullRoot, StringComparison.OrdinalIgnoreCase)
                || fullCandidate.StartsWith(fullRoot + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
        }

        public static string Reason(Exception error)
        {
            string message = error == null ? null : error.GetBaseException().Message;
            return String.IsNullOrWhiteSpace(message) ? "An unknown error occurred." : message;
        }
    }

    // The modern Windows folder dialog; .NET Framework only wraps the old tree one.
    internal static class FolderPicker
    {
        public static string Pick(IntPtr owner, string title, string start)
        {
            IFileOpenDialog dialog = (IFileOpenDialog)new FileOpenDialogClass();
            try
            {
                uint options;
                dialog.GetOptions(out options);
                dialog.SetOptions(options | 0x20 | 0x40 | 0x8); // pick folders, real file system only, keep the current directory
                dialog.SetTitle(title);
                IShellItem folder = Nearest(start);
                if (folder != null) dialog.SetFolder(folder);
                if (dialog.Show(owner) != 0) return null;
                IShellItem picked;
                dialog.GetResult(out picked);
                string path;
                picked.GetDisplayName(0x80058000, out path); // SIGDN_FILESYSPATH
                return path;
            }
            finally { Marshal.ReleaseComObject(dialog); }
        }

        private static IShellItem Nearest(string path)
        {
            try
            {
                while (!String.IsNullOrEmpty(path) && !Directory.Exists(path)) path = Path.GetDirectoryName(path);
                if (String.IsNullOrEmpty(path)) return null;
                Guid id = typeof(IShellItem).GUID;
                IShellItem item;
                return SHCreateItemFromParsingName(path, IntPtr.Zero, ref id, out item) == 0 ? item : null;
            }
            catch (ArgumentException) { return null; }
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHCreateItemFromParsingName(string path, IntPtr context, ref Guid id, out IShellItem item);

        [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
        private class FileOpenDialogClass { }

        [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IShellItem
        {
            void BindToHandler(IntPtr context, ref Guid handler, ref Guid id, out IntPtr result);
            void GetParent(out IShellItem parent);
            void GetDisplayName(uint form, [MarshalAs(UnmanagedType.LPWStr)] out string name);
            void GetAttributes(uint mask, out uint attributes);
            void Compare(IShellItem other, uint hint, out int order);
        }

        // Only the methods used here have real signatures; the rest hold their place in the table.
        [ComImport, Guid("d57c7288-d4ad-4768-be02-9d969532d960"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IFileOpenDialog
        {
            [PreserveSig] int Show(IntPtr owner);
            void SetFileTypes();
            void SetFileTypeIndex();
            void GetFileTypeIndex();
            void Advise();
            void Unadvise();
            void SetOptions(uint options);
            void GetOptions(out uint options);
            void SetDefaultFolder(IShellItem folder);
            void SetFolder(IShellItem folder);
            void GetFolder(out IShellItem folder);
            void GetCurrentSelection(out IShellItem item);
            void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
            void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
            void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
            void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
            void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
            void GetResult(out IShellItem item);
        }
    }
}
