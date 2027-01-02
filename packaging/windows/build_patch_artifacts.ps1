[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$BaseStageDir,
    [Parameter(Mandatory = $true)][string]$TargetStageDir,
    [Parameter(Mandatory = $true)][string]$BaseVersion,
    [Parameter(Mandatory = $true)][string]$TargetVersion,
    [string]$RepoRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$OutputDir = "",
    [string]$IsccPath = "",
    [string]$CertThumbprint = "",
    [string]$PfxPath = "",
    [string]$SignCommand = "",
    [string]$TimestampUrl = "",
    [switch]$RequireSigning
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepoRoot = [IO.Path]::GetFullPath($RepoRoot)
$BaseStageDir = [IO.Path]::GetFullPath($BaseStageDir)
$TargetStageDir = [IO.Path]::GetFullPath($TargetStageDir)
if (-not $OutputDir) { $OutputDir = Join-Path $RepoRoot "packaging\dist-win" }
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
$BaseRoot = Join-Path $BaseStageDir "Recast"
$TargetRoot = Join-Path $TargetStageDir "Recast"
$PatchRoot = Join-Path $OutputDir "patch-stage\Recast"
$maxReleaseBytes = [long]2000000000
$CertThumbprint = if ($CertThumbprint) { $CertThumbprint } else { [Environment]::GetEnvironmentVariable("RECAST_SIGN_THUMBPRINT") }
$PfxPath = if ($PfxPath) { $PfxPath } else { [Environment]::GetEnvironmentVariable("RECAST_SIGN_PFX") }
$SignCommand = if ($SignCommand) { $SignCommand } else { [Environment]::GetEnvironmentVariable("RECAST_SIGN_COMMAND") }
$TimestampUrl = if ($TimestampUrl) { $TimestampUrl } else { [Environment]::GetEnvironmentVariable("RECAST_SIGN_TIMESTAMP_URL") }
$signingModeCount = @(@($CertThumbprint, $PfxPath, $SignCommand) | Where-Object { $_ }).Count
if ($signingModeCount -gt 1) { throw "Configure exactly one signing mode: certificate thumbprint, PFX, or sign command." }
$signingConfigured = $signingModeCount -eq 1
if ($RequireSigning -and -not $signingConfigured) {
    throw "Signing is required, but no signing credentials were provided. Use -CertThumbprint, -PfxPath, -SignCommand, or RECAST_SIGN_* environment variables."
}
$SignScript = Join-Path $PSScriptRoot "sign_binary.ps1"
if ($signingConfigured -and -not (Test-Path -LiteralPath $SignScript -PathType Leaf)) {
    throw "The reusable signing script was not found: $SignScript"
}

function Invoke-WithSigningEnvironment([scriptblock]$Action) {
    $names = @("RECAST_SIGN_THUMBPRINT", "RECAST_SIGN_PFX", "RECAST_SIGN_COMMAND", "RECAST_SIGN_TIMESTAMP_URL")
    $oldValues = @{}
    foreach ($name in $names) { $oldValues[$name] = [Environment]::GetEnvironmentVariable($name, "Process") }
    try {
        [Environment]::SetEnvironmentVariable("RECAST_SIGN_THUMBPRINT", $CertThumbprint, "Process")
        [Environment]::SetEnvironmentVariable("RECAST_SIGN_PFX", $PfxPath, "Process")
        [Environment]::SetEnvironmentVariable("RECAST_SIGN_COMMAND", $SignCommand, "Process")
        [Environment]::SetEnvironmentVariable("RECAST_SIGN_TIMESTAMP_URL", $TimestampUrl, "Process")
        & $Action
    } finally {
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $oldValues[$name], "Process") }
    }
}

function Invoke-SignBinary([string]$FilePath) {
    Invoke-WithSigningEnvironment {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $SignScript -Path $FilePath
        if ($LASTEXITCODE -ne 0) { throw "sign_binary.ps1 failed with exit code $LASTEXITCODE for $FilePath." }
    }
}

function Get-RelativePath([string]$Root, [string]$Path) {
    $rootFull = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    $pathFull = [IO.Path]::GetFullPath($Path)
    $rootUri = New-Object System.Uri($rootFull)
    $pathUri = New-Object System.Uri($pathFull)
    return [Uri]::UnescapeDataString($rootUri.MakeRelativeUri($pathUri).ToString()).Replace('/', '\')
}

foreach ($root in @($BaseRoot, $TargetRoot)) {
    if (-not (Test-Path -LiteralPath (Join-Path $root "Recast.exe") -PathType Leaf)) {
        throw "A complete staged Recast app was not found at $root."
    }
}
foreach ($version in @($BaseVersion, $TargetVersion)) {
    if ($version -notmatch '^\d+(\.\d+){1,3}$') { throw "Invalid numeric version: $version" }
}
if ([version]$TargetVersion -le [version]$BaseVersion) {
    throw "Target version $TargetVersion must be newer than base version $BaseVersion."
}

if (-not $IsccPath) {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $candidates = @(
        (Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "Programs\Antigravity IDE\resources\app\node_modules\innosetup\bin\ISCC.exe"),
        (Join-Path ([Environment]::GetFolderPath("ProgramFiles")) "Inno Setup 6\ISCC.exe")
    )
    $IsccPath = if ($command) { $command.Source } else { $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
}
if (-not $IsccPath -or -not (Test-Path -LiteralPath $IsccPath -PathType Leaf)) {
    throw "ISCC.exe was not found."
}

if ($signingConfigured) {
    Invoke-SignBinary (Join-Path $TargetRoot "Recast.exe")
}

if (Test-Path -LiteralPath (Join-Path $OutputDir "patch-stage")) {
    Remove-Item -LiteralPath (Join-Path $OutputDir "patch-stage") -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $PatchRoot | Out-Null

function Get-RelativeFiles([string]$Root) {
    $result = @{}
    foreach ($file in Get-ChildItem -LiteralPath $Root -File -Recurse -Force) {
        $relative = (Get-RelativePath $Root $file.FullName).Replace('\', '/')
        if ($relative -match '(^|/)__pycache__(/|$)' -or
            $relative -match '^data/' -or
            $relative -ieq 'portable.marker' -or
            $relative -ieq 'allow-model-downloads.marker' -or
            $relative -match '^app/models/' -or
            $relative -match '^app/optional/tensorrt-rtx/cache/' -or
            $relative -match '[.]pyc$') { continue }
        $result[$relative] = $file.FullName
    }
    return $result
}

$baseFiles = Get-RelativeFiles $BaseRoot
$targetFiles = Get-RelativeFiles $TargetRoot
$removed = @($baseFiles.Keys | Where-Object { -not $targetFiles.ContainsKey($_) })
$unsafeRemoved = @($removed | Where-Object {
    $_ -notmatch '^web/dist/assets/[A-Za-z0-9._-]+-[A-Za-z0-9_-]{8,}\.(js|css|woff2)$'
})
if ($unsafeRemoved.Count -gt 0) {
    throw "This update removes non-cacheable staged files and must ship as a full installer: $($unsafeRemoved -join ', ')"
}

$changed = [Collections.Generic.List[string]]::new()
foreach ($relative in $targetFiles.Keys) {
    $source = $targetFiles[$relative]
    $copy = -not $baseFiles.ContainsKey($relative)
    if (-not $copy) {
        $oldHash = (Get-FileHash -LiteralPath $baseFiles[$relative] -Algorithm SHA256).Hash
        $newHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
        $copy = $oldHash -ne $newHash
    }
    if ($copy) {
        $destination = Join-Path $PatchRoot ($relative.Replace('/', '\'))
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
        Copy-Item -LiteralPath $source -Destination $destination -Force
        $changed.Add($relative)
    }
}
if (-not $changed.Contains("Recast.exe")) {
    throw "The patch must contain the new Recast.exe so its version and launcher changes are replaced together."
}

$manifest = [ordered]@{
    schema = 1
    kind = "patch"
    from_version = $BaseVersion
    to_version = $TargetVersion
    architecture = "win-x64"
    changed_files = @($changed | Sort-Object)
    removed_files = @()
    retained_obsolete_assets = @($removed | Sort-Object)
}
$manifestPath = Join-Path (Split-Path -Parent $PatchRoot) "patch-manifest.json"
[IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 5) + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))

$installerScript = Join-Path $PSScriptRoot "recast.iss"
$isccArgs = @(
    "/DSourceDir=$($PatchRoot.TrimEnd('\'))",
    "/DOutputDir=$OutputDir",
    "/DMyAppVersion=$TargetVersion",
    "/DIsPatch=yes",
    "/DPatchFromVersion=$BaseVersion",
    "/DIncludeOfflineModels=no",
    "/FRecast-Patch-v$TargetVersion-from-v$BaseVersion",
    $installerScript
)
if ($signingConfigured) {
    $isccArgs += @(
        "/DSignedBuild=yes",
        "/SRecastSign=powershell.exe -NoProfile -ExecutionPolicy Bypass -File \`"$SignScript\`" -Path `$f"
    )
    Invoke-WithSigningEnvironment {
        & $IsccPath @isccArgs
        if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed with exit code $LASTEXITCODE." }
    }
} else {
    & $IsccPath @isccArgs
    if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed with exit code $LASTEXITCODE." }
}
$patchExe = Join-Path $OutputDir "Recast-Patch-v$TargetVersion-from-v$BaseVersion.exe"
if (-not (Test-Path -LiteralPath $patchExe -PathType Leaf)) { throw "The patch installer was not created: $patchExe" }
$patchAssetPrefix = "Recast-Patch-v$TargetVersion-from-v$BaseVersion"
$patchAssetPattern = '^' + [regex]::Escape($patchAssetPrefix) + '(?:-\d+\.bin|\.exe)$'
$patchAssets = @(Get-ChildItem -LiteralPath $OutputDir -File | Where-Object { $_.Name -match $patchAssetPattern })
foreach ($file in $patchAssets) {
    if ($file.Length -ge $maxReleaseBytes) {
        throw "Patch asset $($file.Name) is $($file.Length) bytes; each asset must be strictly smaller than $maxReleaseBytes bytes."
    }
}
Write-Host "Built exact-base patch $patchExe with $($changed.Count) changed files."
