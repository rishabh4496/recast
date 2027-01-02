using System;
using System.IO;
using RecastBootstrapper.UI;

internal static partial class BootstrapperTests
{
    // The final screen must not claim a clean temporary folder when files were kept.
    private static void TestFinishedSummaryReportsKeptFiles(string dir)
    {
        string kept = SetupWindow.FinishedSummary(false, Path.Combine(dir, "RecastOnlineSetup-v1.1.0"));
        Assert(kept.IndexOf("were cleaned up", StringComparison.Ordinal) < 0,
            "the finish screen claims a cleanup that did not happen: " + kept);
        Assert(kept.IndexOf("could not be removed", StringComparison.Ordinal) >= 0, "kept files are not reported: " + kept);
        Assert(kept.IndexOf("RecastOnlineSetup-v1.1.0", StringComparison.Ordinal) >= 0, "the leftover folder is not named: " + kept);

        string cleaned = SetupWindow.FinishedSummary(true, Path.Combine(dir, "RecastOnlineSetup-v1.1.0"));
        Assert(cleaned.IndexOf("Temporary setup files were cleaned up.", StringComparison.Ordinal) >= 0,
            "a clean install lost its cleanup message: " + cleaned);
    }
}
