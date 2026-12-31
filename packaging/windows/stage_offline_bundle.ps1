[CmdletBinding()]
param(
    [string]$RepoRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$AssetsRoot = "F:\Recast",
    [string]$FfmpegBinDir = "D:\ffmpeg\bin",
    [string]$ClipCacheDir = (Join-Path $env:USERPROFILE ".cache\clip"),
    [string]$TauriExePath = "",
    [string]$StageDir = "",
    [switch]$RebuildPython
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $StageDir) { $StageDir = Join-Path $RepoRoot "packaging\out" }
$StageDir = [IO.Path]::GetFullPath($StageDir)
$RepoRoot = [IO.Path]::GetFullPath($RepoRoot)
$AssetsRoot = [IO.Path]::GetFullPath($AssetsRoot)
$RecastRoot = Join-Path $StageDir "Recast"
$RuntimeRoot = Join-Path $RecastRoot "runtime\python"
$UvPath = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
if (-not (Test-Path -LiteralPath $UvPath -PathType Leaf)) {
    $uv = Get-Command uv.exe -ErrorAction SilentlyContinue
    if ($uv) { $UvPath = $uv.Source }
}
if (-not (Test-Path -LiteralPath $UvPath -PathType Leaf)) {
    throw "Astral uv was not found. Install uv or add uv.exe to PATH."
}

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Copy-RequiredFile {
    param([string]$Source, [string]$Destination)
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        throw "Required offline bundle input is missing: $Source"
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
}

function Copy-RequiredTree {
    param([string]$Source, [string]$Destination)
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Required offline bundle directory is missing: $Source"
    }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    Get-ChildItem -LiteralPath $Source -Force | Copy-Item -Destination $Destination -Recurse -Force
}

function Ensure-MsvcRuntime {
    param([string]$PythonDirectory)
    $names = @("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")
    $redistRoots = @()
    $programFiles = [Environment]::GetFolderPath("ProgramFiles")
    if ($env:VCToolsRedistDir) {
        $redistRoots += Join-Path $env:VCToolsRedistDir "x64\Microsoft.VC143.CRT"
        $redistRoots += Join-Path $env:VCToolsRedistDir "x64\Microsoft.VC142.CRT"
    }
    foreach ($vsEdition in @("Community", "Professional", "Enterprise", "BuildTools")) {
        $redistRoots += Join-Path $programFiles "Microsoft Visual Studio\2022\$vsEdition\VC\Redist\MSVC"
        $redistRoots += Join-Path $programFiles "Microsoft Visual Studio\2022\$vsEdition\VC\Redist\MSVC\*\x64\Microsoft.VC143.CRT"
    }
    $redistFiles = @{}
    foreach ($root in $redistRoots) {
        foreach ($candidate in @(Get-ChildItem -Path $root -Filter "*.dll" -File -ErrorAction SilentlyContinue)) {
            if (($names -contains $candidate.Name) -and -not $redistFiles.ContainsKey($candidate.Name)) {
                $redistFiles[$candidate.Name] = $candidate.FullName
            }
        }
    }
    foreach ($name in $names) {
        $destination = Join-Path $PythonDirectory $name
        if (Test-Path -LiteralPath $destination -PathType Leaf) { continue }
        $source = $redistFiles[$name]
        if (-not $source) {
            $systemDll = Join-Path $env:WINDIR "System32\$name"
            if (Test-Path -LiteralPath $systemDll -PathType Leaf) { $source = $systemDll }
        }
        if (-not $source) {
            throw "Could not locate required MSVC runtime DLL $name in the Python tree, Visual Studio redist, or System32."
        }
        Copy-Item -LiteralPath $source -Destination $destination -Force
    }
}

if ($RebuildPython -and (Test-Path -LiteralPath $RuntimeRoot)) {
    Remove-Item -LiteralPath $RuntimeRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $RecastRoot | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $RuntimeRoot "python.exe") -PathType Leaf)) {
    Invoke-Checked $UvPath @("python", "install", "3.12")
    $foundPython = (& $UvPath python find "3.12" | Select-Object -First 1).Trim()
    if (-not $foundPython -or -not (Test-Path -LiteralPath $foundPython -PathType Leaf)) {
        throw "uv python find 3.12 did not return an installed interpreter."
    }
    $pythonBuildRoot = Split-Path -Parent $foundPython
    if (-not (Test-Path -LiteralPath (Join-Path $pythonBuildRoot "python.exe") -PathType Leaf)) {
        throw "The uv Python 3.12 install is not a standalone CPython root: $pythonBuildRoot"
    }
    Copy-RequiredTree $pythonBuildRoot $RuntimeRoot
}
$RuntimePython = Join-Path $RuntimeRoot "python.exe"
if (Test-Path -LiteralPath (Join-Path $RuntimeRoot "pyvenv.cfg")) {
    throw "runtime\python must be relocatable standalone CPython, not a virtual environment."
}
Ensure-MsvcRuntime $RuntimeRoot
$oldPythonNoUserSite = $env:PYTHONNOUSERSITE
try {
    $env:PYTHONNOUSERSITE = "1"
    Invoke-Checked $RuntimePython @("-c", "import tkinter; print(tkinter.TkVersion)")
} finally {
    $env:PYTHONNOUSERSITE = $oldPythonNoUserSite
}

$insightfaceWheel = Join-Path $RepoRoot "app\vendor\insightface-0.7.3-cp312-cp312-win_amd64.whl"
$requirementsEngine = Join-Path $RepoRoot "app\requirements-engine.txt"
$requirementsServer = Join-Path $RepoRoot "server\requirements.txt"
Copy-RequiredFile $requirementsEngine (Join-Path $RecastRoot "app\requirements-engine.txt")
Copy-RequiredFile $requirementsServer (Join-Path $RecastRoot "server\requirements.txt")
$oldPythonNoUserSite = $env:PYTHONNOUSERSITE
try {
    $env:PYTHONNOUSERSITE = "1"
    Invoke-Checked $UvPath @("pip", "install", "--python", $RuntimePython, "--system", "torch==2.13.0", "torchvision==0.28.0", "--index-url", "https://download.pytorch.org/whl/cu126")
    Invoke-Checked $UvPath @("pip", "install", "--python", $RuntimePython, "--system", $insightfaceWheel, "-r", $requirementsEngine, "-r", $requirementsServer)
} finally {
    $env:PYTHONNOUSERSITE = $oldPythonNoUserSite
}

$trtTarget = Join-Path $RecastRoot "app\optional\tensorrt-rtx"
if (Test-Path -LiteralPath $trtTarget) {
    Remove-Item -LiteralPath $trtTarget -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $trtTarget | Out-Null
Invoke-Checked $UvPath @(
    "pip", "install", "--python", $RuntimePython, "--target", $trtTarget, "--no-deps", "--only-binary=:all:",
    "onnxconverter-common==1.16.0",
    "tensorrt-rtx-cu12-libs==1.8.2.18",
    "tensorrt-rtx-cu12-bindings==1.8.2.18"
)
@{
    packages = @(
        "onnxconverter-common==1.16.0",
        "tensorrt-rtx-cu12-libs==1.8.2.18",
        "tensorrt-rtx-cu12-bindings==1.8.2.18"
    )
    python = "3.12"
    install_mode = "offline-bundle"
} | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $trtTarget ".recast-setup-tensorrt.json") -Encoding utf8

foreach ($relativeTree in @("app\roop", "app\clip", "app\models")) {
    $stagedTree = Join-Path $RecastRoot $relativeTree
    if (Test-Path -LiteralPath $stagedTree) {
        Remove-Item -LiteralPath $stagedTree -Recurse -Force
    }
}
Copy-RequiredTree (Join-Path $RepoRoot "app\roop") (Join-Path $RecastRoot "app\roop")
Copy-RequiredTree (Join-Path $RepoRoot "app\clip") (Join-Path $RecastRoot "app\clip")
$modelsSource = Join-Path $AssetsRoot "app\models"
$modelsTarget = Join-Path $RecastRoot "app\models"
$tierOneModels = @(
    "alphaface_256.onnx",
    "buffalo_l\1k3d68.onnx",
    "buffalo_l\2d106det.onnx",
    "buffalo_l\det_10g.onnx",
    "buffalo_l\genderage.onnx",
    "buffalo_l\w600k_r50.onnx",
    "CLIP\rd64-uni-refined.pth",
    "CLIP\ViT-B-16.pt",
    "CodeFormer\CodeFormerv0.1.onnx",
    "DMDNet.pth",
    "GFPGANv1.4.onnx",
    "GPEN-BFR-256.onnx",
    "GPEN-BFR-512.onnx",
    "GPEN-BFR-1024.onnx",
    "hrffa.onnx",
    "hyperswap_1a_256.onnx",
    "hyperswap_zero_256.onnx",
    "inswapper_128.onnx",
    "inswapper_128_emap.npy",
    "restoreformer_plus_plus.onnx",
    "scrfd_34g_gnkps.onnx",
    "transnetv2.onnx",
    "xseg.onnx",
    "xseg_2.onnx"
)
foreach ($relativeModel in ($tierOneModels | Where-Object { $_ -ne "CLIP\ViT-B-16.pt" })) {
    Copy-RequiredFile (Join-Path $modelsSource $relativeModel) (Join-Path $modelsTarget $relativeModel)
}
Copy-RequiredFile (Join-Path $ClipCacheDir "ViT-B-16.pt") (Join-Path $modelsTarget "CLIP\ViT-B-16.pt")
if (Test-Path -LiteralPath (Join-Path $modelsTarget "buffalo_l.zip")) {
    Remove-Item -LiteralPath (Join-Path $modelsTarget "buffalo_l.zip") -Force
}
Get-ChildItem -LiteralPath $modelsTarget -Recurse -File -Filter "*.part" -ErrorAction SilentlyContinue |
    Remove-Item -Force
if (Test-Path -LiteralPath (Join-Path $modelsTarget "fast")) {
    Remove-Item -LiteralPath (Join-Path $modelsTarget "fast") -Recurse -Force
}

Copy-RequiredFile (Join-Path $FfmpegBinDir "ffmpeg.exe") (Join-Path $RecastRoot "bin\ffmpeg.exe")
Copy-RequiredFile (Join-Path $FfmpegBinDir "ffprobe.exe") (Join-Path $RecastRoot "bin\ffprobe.exe")

$serverTarget = Join-Path $RecastRoot "server"
if (Test-Path -LiteralPath $serverTarget) {
    Remove-Item -LiteralPath $serverTarget -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $serverTarget | Out-Null
& robocopy.exe (Join-Path $RepoRoot "server") $serverTarget /E /R:2 /W:1 /XD tests __pycache__ /XF *.pyc
if ($LASTEXITCODE -ge 8) { throw "robocopy failed while staging server (exit code $LASTEXITCODE)." }
$webTarget = Join-Path $RecastRoot "web\dist"
if (Test-Path -LiteralPath $webTarget) {
    Remove-Item -LiteralPath $webTarget -Recurse -Force
}
Copy-RequiredTree (Join-Path $RepoRoot "web\dist") $webTarget

if (-not $TauriExePath) {
    $TauriExePath = Join-Path $RepoRoot "desktop\src-tauri\target\release\recast-desktop.exe"
}
Copy-RequiredFile $TauriExePath (Join-Path $RecastRoot "Recast.exe")
foreach ($document in @("OFFLINE_README.md", "THIRD_PARTY_NOTICES.md")) {
    Copy-RequiredFile (Join-Path $RepoRoot $document) (Join-Path $RecastRoot $document)
}

foreach ($name in @("pip-cache", ".cache")) {
    $path = Join-Path $RuntimeRoot $name
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
foreach ($root in @($RuntimeRoot, $trtTarget, $serverTarget, (Join-Path $RecastRoot "app"))) {
    Get-ChildItem -LiteralPath $root -Directory -Recurse -Force -Filter "__pycache__" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Get-ChildItem -LiteralPath $root -File -Recurse -Force -Filter "*.pyc" -ErrorAction SilentlyContinue |
        Remove-Item -Force
}
Get-ChildItem -LiteralPath $RuntimeRoot -File -Recurse -Force -Filter "direct_url.json" -ErrorAction SilentlyContinue |
    Remove-Item -Force
Get-ChildItem -LiteralPath $trtTarget -File -Recurse -Force |
    Where-Object { $_.Extension -in @(".plan", ".rcache") -or $_.Name -eq "RECORD" } |
    Remove-Item -Force
Get-ChildItem -LiteralPath $trtTarget -Directory -Recurse -Force -Filter "cache" |
    Remove-Item -Recurse -Force

Write-Host "Offline bundle staged at $RecastRoot"
