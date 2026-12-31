[CmdletBinding()]
param(
    [string]$RepoRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$StageDir = "",
    [string]$OutputDir = "",
    [string]$MyAppVersion = "0.4.4",
    [string]$IsccPath = "",
    [string]$SevenZipPath = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepoRoot = [IO.Path]::GetFullPath($RepoRoot)
if (-not $StageDir) { $StageDir = Join-Path $RepoRoot "packaging\out" }
if (-not $OutputDir) { $OutputDir = Join-Path $RepoRoot "packaging\dist-win" }
$StageDir = [IO.Path]::GetFullPath($StageDir)
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
$SourceDir = Join-Path $StageDir "Recast"
$InstallerScript = Join-Path $PSScriptRoot "recast.iss"
$maxReleaseBytes = [long]2000000000
$localAppData = [Environment]::GetFolderPath("LocalApplicationData")
$programFiles = [Environment]::GetFolderPath("ProgramFiles")
$programFilesX86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")

if (-not $IsccPath) {
    $isccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $isccCandidates = @(
        (Join-Path $localAppData "Programs\Antigravity IDE\resources\app\node_modules\innosetup\bin\ISCC.exe"),
        (Join-Path $programFiles "Inno Setup 6\ISCC.exe")
    )
    if ($programFilesX86) { $isccCandidates += Join-Path $programFilesX86 "Inno Setup 6\ISCC.exe" }
    $IsccPath = if ($isccCommand) { $isccCommand.Source } else { $isccCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
}
if (-not $SevenZipPath) {
    $sevenZipCommand = Get-Command 7z.exe -ErrorAction SilentlyContinue
    $sevenZipCandidates = @(
        (Join-Path $localAppData "Programs\7-Zip\7z.exe"),
        (Join-Path $programFiles "7-Zip\7z.exe"),
        (Join-Path $programFiles "NVIDIA Corporation\NVIDIA App\7z.exe")
    )
    if ($programFilesX86) { $sevenZipCandidates += Join-Path $programFilesX86 "7-Zip\7z.exe" }
    $SevenZipPath = if ($sevenZipCommand) { $sevenZipCommand.Source } else { $sevenZipCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
}
if (-not $IsccPath) { throw "ISCC.exe was not found on PATH or in standard Inno Setup locations." }
if (-not $SevenZipPath) { throw "7z.exe was not found on PATH or in standard 7-Zip locations." }
foreach ($required in @($IsccPath, $SevenZipPath, $InstallerScript, $SourceDir)) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Required release input was not found: $required" }
}
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "Recast.exe"))) {
    throw "The staged Recast.exe is missing from $SourceDir."
}
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
Get-ChildItem -LiteralPath $OutputDir -File | Where-Object {
    $_.Name -like "Recast-Setup-v*.exe" -or
    $_.Name -like "Recast-Setup-v*.bin" -or
    $_.Name -like "Recast-Portable-v*.7z*" -or
    $_.Name -in @("SHA256SUMS.txt", "RELEASE_MANIFEST.json")
} | Remove-Item -Force

$portableMarker = Join-Path $SourceDir "portable.marker"
# Ensure prior smoke tests never leave machine-specific bytecode in the release artifacts.
Get-ChildItem -LiteralPath $SourceDir -Directory -Recurse -Force -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Get-ChildItem -LiteralPath $SourceDir -File -Recurse -Force -Filter "*.pyc" -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $portableMarker) {
    try {
        Remove-Item -LiteralPath $portableMarker -Force -ErrorAction Stop
    } catch {
        throw "Could not remove stale portable marker before ISCC: $portableMarker. $($_.Exception.Message)"
    }
    if (Test-Path -LiteralPath $portableMarker) {
        throw "Stale portable marker still exists before ISCC: $portableMarker"
    }
}

$isccArgs = @(
    "/DSourceDir=$SourceDir",
    "/DOutputDir=$OutputDir",
    "/DMyAppVersion=$MyAppVersion",
    $InstallerScript
)
& $IsccPath @isccArgs
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed with exit code $LASTEXITCODE." }

$portableArchive = Join-Path $OutputDir "Recast-Portable-v$MyAppVersion-win64.7z"
try {
    [IO.File]::WriteAllText($portableMarker, "Recast portable mode", [Text.UTF8Encoding]::new($false))
    Push-Location $StageDir
    try {
        & $SevenZipPath "a" "-t7z" "-mx=1" "-mmt=on" "-v1900m" $portableArchive "Recast\*"
        if ($LASTEXITCODE -ne 0) { throw "7-Zip failed with exit code $LASTEXITCODE." }
    } finally {
        Pop-Location
    }
} finally {
    if (Test-Path -LiteralPath $portableMarker) {
        Remove-Item -LiteralPath $portableMarker -Force
    }
}

$apkSource = Join-Path $RepoRoot "web\dist\recast.apk"
if (-not (Test-Path -LiteralPath $apkSource -PathType Leaf)) { throw "The bundled APK is missing: $apkSource" }
Copy-Item -LiteralPath $apkSource -Destination (Join-Path $OutputDir "recast.apk") -Force

foreach ($metadataName in @("SHA256SUMS.txt", "RELEASE_MANIFEST.json")) {
    $metadataPath = Join-Path $OutputDir $metadataName
    if (Test-Path -LiteralPath $metadataPath) { Remove-Item -LiteralPath $metadataPath -Force }
}
$releaseFiles = @(Get-ChildItem -LiteralPath $OutputDir -File | Sort-Object Name)
if (-not $releaseFiles) { throw "No release artifacts were produced in $OutputDir." }
foreach ($file in $releaseFiles) {
    if ($file.Length -ge $maxReleaseBytes) {
        throw "Release asset $($file.Name) is $($file.Length) bytes; each asset must be strictly smaller than $maxReleaseBytes bytes."
    }
}
$hashRows = foreach ($file in $releaseFiles) {
    $digest = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$digest  $($file.Name)"
}
$sumsText = ($hashRows -join "`n") + "`n"
[IO.File]::WriteAllText((Join-Path $OutputDir "SHA256SUMS.txt"), $sumsText, [Text.Encoding]::ASCII)
$manifest = [ordered]@{
    product = "Recast"
    version = $MyAppVersion
    platform = "win64"
    github_release_max_bytes = $maxReleaseBytes
    assets = @(
        foreach ($file in $releaseFiles) {
            [ordered]@{
                name = $file.Name
                size_bytes = $file.Length
                sha256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    )
}
$manifestJson = $manifest | ConvertTo-Json -Depth 5
[IO.File]::WriteAllText((Join-Path $OutputDir "RELEASE_MANIFEST.json"), $manifestJson + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
foreach ($file in Get-ChildItem -LiteralPath $OutputDir -File) {
    if ($file.Length -ge $maxReleaseBytes) {
        throw "Release asset $($file.Name) is $($file.Length) bytes; each asset must be strictly smaller than $maxReleaseBytes bytes."
    }
}
Write-Host "Release artifacts and checksums written to $OutputDir"
