param(
    [string]$Version = "",
    [string]$OutputDir = (Join-Path $PSScriptRoot "dist"),
    [string]$InnoCompiler = "",
    [string]$TauriExePath = ""
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$innoScript = Join-Path $repoRoot "packaging\windows\recast.iss"
$modelManifest = Join-Path $PSScriptRoot "model-assets.json"
$runtimeManifest = Join-Path $PSScriptRoot "runtime-assets.json"
$program = Join-Path $PSScriptRoot "Program.cs"
$core = Join-Path $PSScriptRoot "Bootstrapper.Core.cs"
$uiDir = Join-Path $PSScriptRoot "ui"
$appIcon = Join-Path $repoRoot "desktop\src-tauri\icons\icon.ico"

if ([string]::IsNullOrWhiteSpace($Version)) {
    $initPy = Join-Path $repoRoot "server\__init__.py"
    $m = [regex]::Match((Get-Content -LiteralPath $initPy -Raw), 'VERSION\s*=\s*"([^"]+)"')
    if (-not $m.Success) { throw "Could not determine Recast version from server/__init__.py. Pass -Version." }
    $Version = $m.Groups[1].Value
}

if ([string]::IsNullOrWhiteSpace($TauriExePath)) {
    $candidates = @(
        (Join-Path $repoRoot "desktop\src-tauri\target\release\recast-desktop.exe"),
        (Join-Path $repoRoot "packaging\out\Recast\Recast.exe")
    )
    $TauriExePath = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $TauriExePath -or -not (Test-Path -LiteralPath $TauriExePath -PathType Leaf)) {
    throw "Recast desktop executable not found. Build desktop/src-tauri first or pass -TauriExePath."
}
if (-not (Test-Path -LiteralPath (Join-Path $repoRoot "web\dist\index.html") -PathType Leaf)) {
    throw "Built React UI is missing at web/dist/index.html. Build web first."
}
if (-not (Test-Path -LiteralPath $modelManifest -PathType Leaf)) { throw "The model manifest is missing." }
if (-not (Test-Path -LiteralPath $runtimeManifest -PathType Leaf)) { throw "The runtime manifest is missing." }
if (-not (Test-Path -LiteralPath $appIcon -PathType Leaf)) { throw "The app icon is missing: $appIcon" }

$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $compiler)) {
    $compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path -LiteralPath $compiler)) { throw "The .NET Framework C# compiler was not found." }

if ([string]::IsNullOrWhiteSpace($InnoCompiler)) {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) { $InnoCompiler = $command.Source }
}
if ([string]::IsNullOrWhiteSpace($InnoCompiler)) {
    $candidate = Join-Path $env:LOCALAPPDATA "Programs\Antigravity IDE\resources\app\node_modules\innosetup\bin\ISCC.exe"
    if (Test-Path -LiteralPath $candidate) { $InnoCompiler = $candidate }
}
if ([string]::IsNullOrWhiteSpace($InnoCompiler)) {
    $candidate = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
    if (Test-Path -LiteralPath $candidate) { $InnoCompiler = $candidate }
}
if (-not (Test-Path -LiteralPath $InnoCompiler)) { throw "Inno Setup's ISCC.exe was not found. Pass -InnoCompiler with its path." }

function Copy-TreeClean([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Required source folder is missing: $Source"
    }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    & robocopy.exe $Source $Destination /E /R:2 /W:1 /XD tests __pycache__ .pytest_cache .mypy_cache .ruff_cache /XF *.pyc *.pyo | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed copying $Source (exit code $LASTEXITCODE)." }
}

function Copy-RequiredFile([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        throw "Required source file is missing: $Source"
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
}

$workspace = Join-Path $env:TEMP ("Recast-bootstrapper-build-" + [guid]::NewGuid().ToString("N"))
$appStage = Join-Path $workspace "app-stage"
$innoOutput = Join-Path $workspace "inno-out"
$appInputsStage = Join-Path $workspace "app-inputs"
$appInputsZip = Join-Path $workspace "app-inputs.zip"
$versionFile = Join-Path $workspace "app-version.txt"

New-Item -ItemType Directory -Force -Path $appStage | Out-Null
New-Item -ItemType Directory -Force -Path $innoOutput | Out-Null
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$bootstrapperPath = Join-Path $OutputDir "Recast-Online-Setup-v$Version.exe"

try {
    # Stage only Recast's own lightweight app files (~16.5 MB uncompressed)
    Copy-RequiredFile $TauriExePath (Join-Path $appStage "Recast.exe")
    Copy-TreeClean (Join-Path $repoRoot "web\dist") (Join-Path $appStage "web\dist")
    Copy-TreeClean (Join-Path $repoRoot "server") (Join-Path $appStage "server")
    Copy-TreeClean (Join-Path $repoRoot "app\roop") (Join-Path $appStage "app\roop")
    Copy-TreeClean (Join-Path $repoRoot "app\clip") (Join-Path $appStage "app\clip")
    Copy-RequiredFile (Join-Path $repoRoot "app\settings.py") (Join-Path $appStage "app\settings.py")
    Copy-RequiredFile (Join-Path $repoRoot "app\LICENSE") (Join-Path $appStage "app\LICENSE")
    Copy-RequiredFile (Join-Path $repoRoot "app\requirements-engine.txt") (Join-Path $appStage "app\requirements-engine.txt")
    Copy-RequiredFile (Join-Path $repoRoot "app\vendor\insightface-0.7.3-cp312-cp312-win_amd64.whl") (Join-Path $appStage "app\vendor\insightface-0.7.3-cp312-cp312-win_amd64.whl")
    Copy-RequiredFile (Join-Path $repoRoot "OFFLINE_README.md") (Join-Path $appStage "OFFLINE_README.md")
    Copy-RequiredFile (Join-Path $repoRoot "CHANGELOG.md") (Join-Path $appStage "CHANGELOG.md")
    Copy-RequiredFile (Join-Path $repoRoot "THIRD_PARTY_NOTICES.md") (Join-Path $appStage "THIRD_PARTY_NOTICES.md")

    $stagedBytes = (Get-ChildItem -LiteralPath $appStage -Recurse -File | Measure-Object Length -Sum).Sum
    Write-Host ("Staged Recast app payload: {0:N2} MiB" -f ($stagedBytes / 1MB))

    # Build tiny single-file Inno app setup (no runtime, no models, no .bin slices)
    $innoArgs = @(
        "/DMyAppVersion=$Version",
        "/DSourceDir=$appStage",
        "/DOutputDir=$innoOutput",
        "/DIncludeOfflineModels=no",
        "/DIncludeRuntime=no",
        "/DIsPatch=no",
        $innoScript
    )
    & $InnoCompiler @innoArgs
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE." }

    $embeddedSetupExe = Join-Path $innoOutput "Recast-Setup-v$Version.exe"
    if (-not (Test-Path -LiteralPath $embeddedSetupExe -PathType Leaf)) {
        throw "Inno Setup did not produce $embeddedSetupExe."
    }
    $extraBins = @(Get-ChildItem -LiteralPath $innoOutput -Filter "*.bin" -File)
    if ($extraBins.Count -gt 0) {
        throw "Expected a single-file app setup without .bin slices, found $($extraBins.Count) .bin files."
    }

    [IO.File]::WriteAllText($versionFile, $Version + "`n", [Text.UTF8Encoding]::new($false))

    # Embed the small runtime inputs so libraries and TensorRT probe install before Inno registers the app.
    $runtimeCfg = Get-Content -LiteralPath $runtimeManifest -Raw | ConvertFrom-Json
    New-Item -ItemType Directory -Force -Path $appInputsStage | Out-Null
    foreach ($rel in @($runtimeCfg.insightfaceWheel, $runtimeCfg.engineRequirements, $runtimeCfg.serverRequirements, "server/setup.py")) {
        $relWin = $rel -replace '/', '\'
        Copy-RequiredFile (Join-Path $appStage $relWin) (Join-Path $appInputsStage $relWin)
    }
    Compress-Archive -Path (Join-Path $appInputsStage "*") -DestinationPath $appInputsZip -Force

    # Compile self-contained credential-free online bootstrapper with embedded app setup
    $frameworkDir = Split-Path -Parent $compiler
    $wpfDir = Join-Path $frameworkDir "WPF"
    $compilerArgs = @(
        "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/out:$bootstrapperPath",
        "/win32icon:$appIcon", "/win32manifest:$(Join-Path $uiDir 'app.manifest')",
        "/r:System.dll", "/r:System.Core.dll",
        "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
        "/r:System.Net.Http.dll", "/r:System.Web.Extensions.dll",
        "/r:$(Join-Path $wpfDir 'PresentationCore.dll')", "/r:$(Join-Path $wpfDir 'PresentationFramework.dll')",
        "/r:$(Join-Path $wpfDir 'WindowsBase.dll')", "/r:$(Join-Path $wpfDir 'UIAutomationTypes.dll')",
        "/r:$(Join-Path $wpfDir 'UIAutomationProvider.dll')", "/r:$(Join-Path $frameworkDir 'System.Xaml.dll')",
        "/resource:$modelManifest,RecastBootstrapper.model-assets.json",
        "/resource:$runtimeManifest,RecastBootstrapper.runtime-assets.json",
        "/resource:$versionFile,RecastBootstrapper.app-version.txt",
        "/resource:$embeddedSetupExe,RecastBootstrapper.Recast-App-Setup.exe",
        "/resource:$appInputsZip,RecastBootstrapper.app-inputs.zip",
        "/resource:$(Join-Path $uiDir 'Theme.xaml'),RecastBootstrapper.ui.Theme.xaml",
        "/resource:$(Join-Path $uiDir 'SetupWindow.xaml'),RecastBootstrapper.ui.SetupWindow.xaml",
        $core, $program
    ) + @(Get-ChildItem -LiteralPath $uiDir -Filter "*.cs" -File | ForEach-Object { $_.FullName })
    & $compiler @compilerArgs
    if ($LASTEXITCODE -ne 0) { throw "The bootstrapper compiler failed with exit code $LASTEXITCODE." }

    $finalSize = (Get-Item -LiteralPath $bootstrapperPath).Length
    $sha256 = (Get-FileHash -LiteralPath $bootstrapperPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host ("Built {0} ({1:N2} MiB)" -f $bootstrapperPath, ($finalSize / 1MB))
    Write-Host ("SHA-256: {0}" -f $sha256)
}
finally {
    if (Test-Path -LiteralPath $workspace) {
        $tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\', '/')
        $resolved = [IO.Path]::GetFullPath($workspace)
        if ($resolved.StartsWith($tempBase + '\', [StringComparison]::OrdinalIgnoreCase) -and
            [IO.Path]::GetFileName($resolved).StartsWith("Recast-bootstrapper-build-", [StringComparison]::Ordinal)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
