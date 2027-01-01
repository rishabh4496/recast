# Compile the engine and window together and run the offline suite without Inno or an app payload.
$ErrorActionPreference = "Stop"
$source = Split-Path -Parent $PSScriptRoot
$root = (Resolve-Path (Join-Path $source "..\..")).Path
$framework = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319"
$work = Join-Path ([IO.Path]::GetTempPath()) ("recast-tests-" + [Guid]::NewGuid().ToString("N"))
$exe = Join-Path $work "Bootstrapper.Tests.exe"
$junction = Join-Path $work "junction"
$target = Join-Path $work "empty"
New-Item -ItemType Directory -Path $work, $target | Out-Null
try {
    New-Item -ItemType Junction -Path $junction -Target $target | Out-Null
    $arguments = @(
        "/nologo", "/langversion:5", "/codepage:65001", "/platform:x64", "/target:exe", "/out:$exe",
        "/define:UI_TESTS", "/main:BootstrapperTests", "/lib:$framework\WPF",
        "/r:System.Net.Http.dll", "/r:System.Web.Extensions.dll", "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll", "/r:System.Xaml.dll", "/r:PresentationCore.dll",
        "/r:PresentationFramework.dll", "/r:WindowsBase.dll", "/r:UIAutomationTypes.dll", "/r:UIAutomationProvider.dll",
        "/resource:$source\ui\Theme.xaml,RecastBootstrapper.ui.Theme.xaml",
        "/resource:$source\ui\SetupWindow.xaml,RecastBootstrapper.ui.SetupWindow.xaml",
        "/resource:$source\model-assets.json,RecastBootstrapper.model-assets.json",
        "/resource:$source\runtime-assets.json,RecastBootstrapper.runtime-assets.json",
        "$source\Bootstrapper.Core.cs", "$source\Program.cs", "$source\ui\*.cs", "$PSScriptRoot\*.cs"
    )
    & (Join-Path $framework "csc.exe") @arguments
    if ($LASTEXITCODE -ne 0) { throw "Test compilation failed." }
    & $exe $root
    if ($LASTEXITCODE -ne 0) { throw "Bootstrapper tests failed." }
}
finally {
    if (Test-Path -LiteralPath $junction) { [IO.Directory]::Delete($junction) }
    if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe }
    [IO.Directory]::Delete($target)
    [IO.Directory]::Delete($work)
}
