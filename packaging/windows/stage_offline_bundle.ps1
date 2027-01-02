[CmdletBinding()]
param(
    [string]$RepoRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$AssetsRoot = $RepoRoot,
    [string]$FfmpegBinDir = "",
    [string]$ClipCacheDir = (Join-Path $RepoRoot "app\models\CLIP"),
    [string]$WheelhouseDir = "",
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
$UvCommand = Get-Command uv.exe -ErrorAction SilentlyContinue
$localAppData = [Environment]::GetFolderPath("LocalApplicationData")
$programFiles = [Environment]::GetFolderPath("ProgramFiles")
$uvCandidates = @(
    (Join-Path $localAppData "Programs\uv\uv.exe"),
    (Join-Path $localAppData "Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"),
    (Join-Path $programFiles "uv\uv.exe")
)
$UvPath = if ($UvCommand) { $UvCommand.Source } else { $uvCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
if (-not $UvPath -or -not (Test-Path -LiteralPath $UvPath -PathType Leaf)) {
    throw "Astral uv was not found. Install uv or add uv.exe to PATH."
}
if (-not [string]::IsNullOrWhiteSpace($WheelhouseDir) -and -not (Test-Path -LiteralPath $WheelhouseDir -PathType Container)) {
    throw "Wheelhouse directory does not exist: $WheelhouseDir"
}
if ([string]::IsNullOrWhiteSpace($FfmpegBinDir)) {
    if ($env:RECAST_FFMPEG_DIR -and (Test-Path -LiteralPath (Join-Path $env:RECAST_FFMPEG_DIR "ffmpeg.exe") -PathType Leaf)) {
        $FfmpegBinDir = $env:RECAST_FFMPEG_DIR
    } else {
        $ffCmd = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
        if ($ffCmd) { $FfmpegBinDir = Split-Path -Parent $ffCmd.Source }
    }
}
if ([string]::IsNullOrWhiteSpace($FfmpegBinDir) -or -not (Test-Path -LiteralPath (Join-Path $FfmpegBinDir "ffmpeg.exe") -PathType Leaf)) {
    throw "FFmpeg directory not found. Pass -FfmpegBinDir or add ffmpeg.exe to PATH."
}

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Invoke-CleanPython {
    param([string]$Program, [string[]]$Arguments)
    $oldPythonNoUserSite = $env:PYTHONNOUSERSITE
    $oldPythonPath = $env:PYTHONPATH
    $oldPythonHome = $env:PYTHONHOME
    $oldPythonDontWriteBytecode = $env:PYTHONDONTWRITEBYTECODE
    try {
        $env:PYTHONNOUSERSITE = "1"
        $env:PYTHONDONTWRITEBYTECODE = "1"
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
        Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
        Invoke-Checked $Program $Arguments
    } finally {
        if ($null -eq $oldPythonNoUserSite) { Remove-Item Env:PYTHONNOUSERSITE -ErrorAction SilentlyContinue }
        else { $env:PYTHONNOUSERSITE = $oldPythonNoUserSite }
        if ($null -eq $oldPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
        else { $env:PYTHONPATH = $oldPythonPath }
        if ($null -eq $oldPythonHome) { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
        else { $env:PYTHONHOME = $oldPythonHome }
        if ($null -eq $oldPythonDontWriteBytecode) { Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue }
        else { $env:PYTHONDONTWRITEBYTECODE = $oldPythonDontWriteBytecode }
    }
}

function Remove-BytecodeArtifacts {
    param([string[]]$Roots)
    foreach ($root in $Roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        Get-ChildItem -LiteralPath $root -Directory -Recurse -Force -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force
        Get-ChildItem -LiteralPath $root -File -Recurse -Force -Filter "*.pyc" -ErrorAction SilentlyContinue |
            Remove-Item -Force
    }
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
$externallyManaged = Join-Path $RuntimeRoot "Lib\EXTERNALLY-MANAGED"
if (Test-Path -LiteralPath $externallyManaged -PathType Leaf) {
    Remove-Item -LiteralPath $externallyManaged -Force
}
$RuntimePython = Join-Path $RuntimeRoot "python.exe"
if (Test-Path -LiteralPath (Join-Path $RuntimeRoot "pyvenv.cfg")) {
    throw "runtime\python must be relocatable standalone CPython, not a virtual environment."
}
Ensure-MsvcRuntime $RuntimeRoot
Invoke-CleanPython $RuntimePython @("-B", "-c", "import tkinter; print(tkinter.TkVersion)")

$insightfaceWheel = Join-Path $RepoRoot "app\vendor\insightface-0.7.3-cp312-cp312-win_amd64.whl"
$requirementsEngine = Join-Path $RepoRoot "app\requirements-engine.txt"
$requirementsServer = Join-Path $RepoRoot "server\requirements.txt"
Copy-RequiredFile $requirementsEngine (Join-Path $RecastRoot "app\requirements-engine.txt")
Copy-RequiredFile $requirementsServer (Join-Path $RecastRoot "server\requirements.txt")
$wheelhouseInstallArgs = @()
$torchIndexArgs = @()
if (-not [string]::IsNullOrWhiteSpace($WheelhouseDir)) {
    $WheelhouseDir = [IO.Path]::GetFullPath($WheelhouseDir)
    $wheelhouseInstallArgs = @("--no-index", "--find-links", $WheelhouseDir, "--find-links", (Join-Path $RepoRoot "app\vendor"))
} else {
    $torchIndexArgs = @("--index-url", "https://download.pytorch.org/whl/cu126", "--extra-index-url", "https://pypi.org/simple")
}
$oldPythonNoUserSite = $env:PYTHONNOUSERSITE
$oldPythonPath = $env:PYTHONPATH
$oldPythonHome = $env:PYTHONHOME
try {
    $env:PYTHONNOUSERSITE = "1"
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
    Invoke-Checked $UvPath (@("pip", "install", "--python", $RuntimePython, "--system", "--break-system-packages", "--link-mode=copy", "torch==2.13.0", "torchvision==0.28.0", "numpy>=1.26,<2.0") + $torchIndexArgs + $wheelhouseInstallArgs)
    Invoke-Checked $UvPath (@("pip", "install", "--python", $RuntimePython, "--system", "--break-system-packages", "--link-mode=copy", $insightfaceWheel, "numpy>=1.26,<2.0", "-r", $requirementsEngine, "-r", $requirementsServer) + $wheelhouseInstallArgs)

    $trtTarget = Join-Path $RecastRoot "app\optional\tensorrt-rtx"
    if (Test-Path -LiteralPath $trtTarget) {
        Remove-Item -LiteralPath $trtTarget -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $trtTarget | Out-Null
    Invoke-Checked $UvPath (@(
        "pip", "install", "--python", $RuntimePython, "--target", $trtTarget, "--no-deps", "--only-binary=:all:", "--link-mode=copy",
        "onnxconverter-common==1.16.0",
        "tensorrt-rtx-cu12-libs==1.8.2.18",
        "tensorrt-rtx-cu12-bindings==1.8.2.18"
    ) + $wheelhouseInstallArgs)
} finally {
    if ($null -eq $oldPythonNoUserSite) { Remove-Item Env:PYTHONNOUSERSITE -ErrorAction SilentlyContinue }
    else { $env:PYTHONNOUSERSITE = $oldPythonNoUserSite }
    if ($null -eq $oldPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    else { $env:PYTHONPATH = $oldPythonPath }
    if ($null -eq $oldPythonHome) { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
    else { $env:PYTHONHOME = $oldPythonHome }
}

foreach ($relativeTree in @("app\roop", "app\clip", "app\models")) {
    $stagedTree = Join-Path $RecastRoot $relativeTree
    if (Test-Path -LiteralPath $stagedTree) {
        Remove-Item -LiteralPath $stagedTree -Recurse -Force
    }
}
Copy-RequiredTree (Join-Path $RepoRoot "app\roop") (Join-Path $RecastRoot "app\roop")
Copy-RequiredTree (Join-Path $RepoRoot "app\clip") (Join-Path $RecastRoot "app\clip")
Copy-RequiredFile (Join-Path $RepoRoot "app\settings.py") (Join-Path $RecastRoot "app\settings.py")
Copy-RequiredFile (Join-Path $RepoRoot "app\LICENSE") (Join-Path $RecastRoot "app\LICENSE")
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
foreach ($document in @("OFFLINE_README.md", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md")) {
    Copy-RequiredFile (Join-Path $RepoRoot $document) (Join-Path $RecastRoot $document)
}

foreach ($name in @("pip-cache", ".cache")) {
    $path = Join-Path $RuntimeRoot $name
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
$bytecodeRoots = @($RuntimeRoot, $trtTarget, $serverTarget, (Join-Path $RecastRoot "app"))
Remove-BytecodeArtifacts $bytecodeRoots
Get-ChildItem -LiteralPath $trtTarget -File -Recurse -Force |
    Where-Object { $_.Extension -in @(".plan", ".rcache") } |
    Remove-Item -Force
Get-ChildItem -LiteralPath $trtTarget -Directory -Recurse -Force -Filter "cache" |
    Remove-Item -Recurse -Force

# pip wrappers in the standalone runtime are binary launchers that embed the build machine's
# interpreter path; the bundle starts python.exe directly and never invokes them.
$runtimeScripts = Join-Path $RuntimeRoot "Scripts"
if (Test-Path -LiteralPath $runtimeScripts -PathType Container) {
    Get-ChildItem -LiteralPath $runtimeScripts -File -Filter "*.exe" -Force | Remove-Item -Force
}

$profilePath = [Environment]::GetFolderPath("UserProfile")
$hostLeakPattern = "(?i)(?:F:[/\\]|[a-z]:[/\\]{1,2}users[/\\]{1,2}[^/\\]+)"
if ($profilePath) { $hostLeakPattern += "|" + [regex]::Escape($profilePath) }
$packageRoots = @($RuntimeRoot, $trtTarget)
# Source files are never deleted here: docstrings in standard-library and PyPI sources legitimately
# contain example host paths. Only install metadata that records the build machine is removed.
$removedMetadata = @()
foreach ($packageRoot in $packageRoots) {
    foreach ($file in @(Get-ChildItem -LiteralPath $packageRoot -File -Recurse -Force)) {
        if ($file.Name -notin @("direct_url.json", "INSTALLER")) { continue }
        if ($file.Directory.Name -notlike "*.dist-info") { continue }
        $contents = [IO.File]::ReadAllText($file.FullName)
        if ($contents -match $hostLeakPattern) {
            $removedMetadata += "$($file.Directory.Name)/$($file.Name)"
            Remove-Item -LiteralPath $file.FullName -Force
        }
    }
}
# RECORD rows: drop rows that name a host path or a metadata file removed above.
foreach ($packageRoot in $packageRoots) {
    foreach ($file in @(Get-ChildItem -LiteralPath $packageRoot -File -Recurse -Force -Filter "RECORD")) {
        $lines = [IO.File]::ReadAllLines($file.FullName)
        $keptLines = @($lines | Where-Object {
            $rowPath = ($_ -split ",", 2)[0]
            $dropRow = $_ -match $hostLeakPattern
            foreach ($removed in $removedMetadata) {
                if ($rowPath -eq $removed -or $rowPath.EndsWith("/" + $removed)) { $dropRow = $true }
            }
            -not $dropRow
        })
        if ($keptLines.Count -ne $lines.Count) {
            [IO.File]::WriteAllText($file.FullName, (($keptLines -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))
        }
    }
}

$verifyCode = @'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
sys.path.insert(0, str(root))
import torch, numpy, insightface, tkinter
from server.setup import TENSORRT_PACKAGES, fingerprint, python_version, tensorrt_satisfied
if not torch.__version__.startswith("2.13.0"):
    raise RuntimeError("torch version must start with 2.13.0, got " + torch.__version__)
if not numpy.__version__.startswith("1."):
    raise RuntimeError("numpy must be version 1.x, got " + numpy.__version__)
if insightface.__version__ != "0.7.3":
    raise RuntimeError("insightface version must be 0.7.3, got " + insightface.__version__)
if not tensorrt_satisfied(target):
    raise RuntimeError("server.setup.tensorrt_satisfied rejected the staged TensorRT RTX package")
print(json.dumps({
    "fingerprint": fingerprint(root, [], (*TENSORRT_PACKAGES, python_version())),
    "packages": TENSORRT_PACKAGES,
    "python": "3.12",
    "install_mode": "offline-bundle",
    "torch": torch.__version__,
    "numpy": numpy.__version__,
    "insightface": insightface.__version__,
    "tkinter": tkinter.TkVersion,
}))
'@
$oldPythonNoUserSite = $env:PYTHONNOUSERSITE
$oldPythonPath = $env:PYTHONPATH
$oldPythonHome = $env:PYTHONHOME
$oldPythonDontWriteBytecode = $env:PYTHONDONTWRITEBYTECODE
$oldNoAlbumentations = $env:NO_ALBUMENTATIONS_UPDATE
try {
    $env:PYTHONNOUSERSITE = "1"
    $env:PYTHONDONTWRITEBYTECODE = "1"
    $env:NO_ALBUMENTATIONS_UPDATE = "1"
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
    $verificationOutput = $verifyCode | & $RuntimePython -B - $RecastRoot $trtTarget
    $verificationExitCode = $LASTEXITCODE
} finally {
    if ($null -eq $oldNoAlbumentations) { Remove-Item Env:NO_ALBUMENTATIONS_UPDATE -ErrorAction SilentlyContinue }
    else { $env:NO_ALBUMENTATIONS_UPDATE = $oldNoAlbumentations }
    if ($null -eq $oldPythonNoUserSite) { Remove-Item Env:PYTHONNOUSERSITE -ErrorAction SilentlyContinue }
    else { $env:PYTHONNOUSERSITE = $oldPythonNoUserSite }
    if ($null -eq $oldPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    else { $env:PYTHONPATH = $oldPythonPath }
    if ($null -eq $oldPythonHome) { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
    else { $env:PYTHONHOME = $oldPythonHome }
    if ($null -eq $oldPythonDontWriteBytecode) { Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue }
    else { $env:PYTHONDONTWRITEBYTECODE = $oldPythonDontWriteBytecode }
}
# Defense in depth: the verifier imports server.setup and the packages, so sweep again after it runs.
Remove-BytecodeArtifacts $bytecodeRoots
if ($verificationExitCode -ne 0) { throw "Runtime post-install verification failed with exit code $verificationExitCode." }
$verification = ($verificationOutput -join "`n") | ConvertFrom-Json
$markerJson = @{
    packages = $verification.packages
    python = $verification.python
    install_mode = $verification.install_mode
    fingerprint = $verification.fingerprint
} | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path $trtTarget ".recast-setup-tensorrt.json"), $markerJson + "`n", [Text.UTF8Encoding]::new($false))

Write-Host "Offline bundle staged at $RecastRoot"
