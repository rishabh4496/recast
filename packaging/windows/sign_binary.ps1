[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string[]]$Path,
    [string]$CertThumbprint = $env:RECAST_SIGN_THUMBPRINT,
    [string]$PfxPath = $env:RECAST_SIGN_PFX,
    [string]$SignCommand = $env:RECAST_SIGN_COMMAND,
    [string]$TimestampUrl = $env:RECAST_SIGN_TIMESTAMP_URL,
    [switch]$SkipTimestamp,
    [switch]$AllowUntrustedTestCert,
    [switch]$Json
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

if (-not $TimestampUrl) { $TimestampUrl = "http://timestamp.digicert.com" }
if ($SkipTimestamp -and -not $AllowUntrustedTestCert) {
    throw "-SkipTimestamp is reserved for local self-signed verification and must be paired with -AllowUntrustedTestCert."
}
$modes = @(
    [bool]$CertThumbprint,
    [bool]$PfxPath,
    [bool]$SignCommand
)
if (@($modes | Where-Object { $_ }).Count -ne 1) {
    throw "Choose exactly one signing mode: -CertThumbprint, -PfxPath, or -SignCommand (or its RECAST_SIGN_* environment variable)."
}
if ($PfxPath -and -not (Test-Path -LiteralPath $PfxPath -PathType Leaf)) {
    throw "The PFX file was not found: $PfxPath"
}
if ($PfxPath -and $null -eq [Environment]::GetEnvironmentVariable("RECAST_SIGN_PFX_PASSWORD")) {
    throw "RECAST_SIGN_PFX_PASSWORD must be set for PFX signing. The password is never written to output."
}

function Find-SignTool {
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }

    $kitsRoot = "C:\Program Files (x86)\Windows Kits\10\bin"
    if (-not (Test-Path -LiteralPath $kitsRoot -PathType Container)) { return $null }
    $candidates = @(Get-ChildItem -LiteralPath $kitsRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $candidate = Join-Path $_.FullName "x64\signtool.exe"
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $version = [version]"0.0"
            if (-not [version]::TryParse($_.Name, [ref]$version)) { $version = [version]"0.0" }
            [pscustomobject]@{ Path = $candidate; Version = $version }
        }
    } | Sort-Object Version -Descending)
    if ($candidates.Count -gt 0) { return $candidates[0].Path }
    return $null
}

function Split-CommandLine([string]$CommandLine) {
    $tokens = New-Object 'System.Collections.Generic.List[string]'
    $builder = New-Object System.Text.StringBuilder
    $inQuotes = $false
    $started = $false
    $index = 0
    while ($index -lt $CommandLine.Length) {
        if (-not $inQuotes -and [char]::IsWhiteSpace($CommandLine[$index])) {
            if ($started) {
                $tokens.Add($builder.ToString())
                [void]$builder.Clear()
                $started = $false
            }
            $index++
            continue
        }

        $slashes = 0
        while ($index -lt $CommandLine.Length -and $CommandLine[$index] -eq '\') {
            $slashes++
            $index++
        }
        if ($index -lt $CommandLine.Length -and $CommandLine[$index] -eq '"') {
            for ($slashIndex = 0; $slashIndex -lt [math]::Floor($slashes / 2); $slashIndex++) {
                [void]$builder.Append('\')
            }
            $started = $true
            if (($slashes % 2) -eq 1) {
                [void]$builder.Append('"')
            } elseif ($inQuotes -and $index + 1 -lt $CommandLine.Length -and $CommandLine[$index + 1] -eq '"') {
                [void]$builder.Append('"')
                $index++
            } else {
                $inQuotes = -not $inQuotes
            }
            $index++
            continue
        }
        for ($slashIndex = 0; $slashIndex -lt $slashes; $slashIndex++) {
            [void]$builder.Append('\')
        }
        if ($index -lt $CommandLine.Length) {
            [void]$builder.Append($CommandLine[$index])
            $started = $true
            $index++
        }
    }
    if ($inQuotes) { throw "The -SignCommand template contains an unmatched quote." }
    if ($started) { $tokens.Add($builder.ToString()) }
    if ($tokens.Count -eq 0) { throw "The -SignCommand template is empty." }
    return $tokens.ToArray()
}

function Test-CodeSigningCertificate($Certificate) {
    if (-not $Certificate.HasPrivateKey) { return $false }
    $ekuExtension = $Certificate.Extensions | Where-Object { $_.Oid.Value -eq "2.5.29.37" } | Select-Object -First 1
    if (-not $ekuExtension) { return $false }
    $eku = [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($ekuExtension, $ekuExtension.Critical)
    return [bool]($eku.EnhancedKeyUsages | Where-Object { $_.Value -eq "1.3.6.1.5.5.7.3.3" })
}

function Get-CodeSigningCertificate([string]$Thumbprint) {
    $wanted = ($Thumbprint -replace '\s', '').ToUpperInvariant()
    if (-not $wanted) { throw "A certificate thumbprint is required." }
    foreach ($store in @(
        [pscustomobject]@{ Path = "Cert:\CurrentUser\My"; Machine = $false },
        [pscustomobject]@{ Path = "Cert:\LocalMachine\My"; Machine = $true }
    )) {
        foreach ($certificate in @(Get-ChildItem -Path $store.Path -ErrorAction SilentlyContinue)) {
            if (($certificate.Thumbprint -replace '\s', '').ToUpperInvariant() -ne $wanted) { continue }
            if (-not (Test-CodeSigningCertificate $certificate)) { continue }
            return [pscustomobject]@{ Certificate = $certificate; Machine = $store.Machine }
        }
    }
    throw "No code-signing certificate with a private key and thumbprint $wanted was found in CurrentUser\My or LocalMachine\My."
}

function Import-PfxCodeSigningCertificate([string]$FilePath) {
    $password = [Environment]::GetEnvironmentVariable("RECAST_SIGN_PFX_PASSWORD")
    $securePassword = ConvertTo-SecureString -String $password -AsPlainText -Force
    $pfxCertificates = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2Collection
    $before = @{}
    $pfxThumbprints = @{}
    $temporaryThumbprints = New-Object 'System.Collections.Generic.List[string]'
    $keepImportedCertificates = $false
    try {
        $pfxCertificates.Import($FilePath, $password, [Security.Cryptography.X509Certificates.X509KeyStorageFlags]::EphemeralKeySet)
        $signingCertificates = @($pfxCertificates | Where-Object { Test-CodeSigningCertificate $_ })
        if ($signingCertificates.Count -ne 1) {
            throw "The PFX must contain exactly one code-signing certificate with a private key."
        }
        $wanted = ($signingCertificates[0].Thumbprint -replace '\s', '').ToUpperInvariant()
        foreach ($certificate in $pfxCertificates) {
            $thumbprint = ($certificate.Thumbprint -replace '\s', '').ToUpperInvariant()
            $pfxThumbprints[$thumbprint] = $true
        }
        $storePath = "Cert:\CurrentUser\My"
        $existingCertificates = @(Get-ChildItem -Path $storePath -ErrorAction SilentlyContinue)
        foreach ($certificate in $existingCertificates) {
            $thumbprint = ($certificate.Thumbprint -replace '\s', '').ToUpperInvariant()
            $before[$thumbprint] = $true
        }
        $matching = @($existingCertificates | Where-Object {
            ($_.Thumbprint -replace '\s', '').ToUpperInvariant() -eq $wanted
        })
        if ($matching.Count -gt 0) {
            if (-not (Test-CodeSigningCertificate $matching[0])) {
                throw "A matching certificate already exists in CurrentUser\My without a usable private key."
            }
            $keepImportedCertificates = $true
            return [pscustomobject]@{ Certificate = $matching[0]; Machine = $false; TemporaryThumbprints = @() }
        }

        $imported = @(Import-PfxCertificate -FilePath $FilePath -CertStoreLocation $storePath -Password $securePassword -ErrorAction Stop)
        foreach ($certificate in $imported) {
            $thumbprint = ($certificate.Thumbprint -replace '\s', '').ToUpperInvariant()
            if (-not $before.ContainsKey($thumbprint) -and -not $temporaryThumbprints.Contains($thumbprint)) {
                $temporaryThumbprints.Add($thumbprint)
            }
        }
        $stored = @(Get-ChildItem -Path $storePath -ErrorAction SilentlyContinue | Where-Object {
            ($_.Thumbprint -replace '\s', '').ToUpperInvariant() -eq $wanted -and (Test-CodeSigningCertificate $_)
        })
        if ($stored.Count -ne 1) { throw "The PFX code-signing certificate could not be imported into CurrentUser\My." }
        $keepImportedCertificates = $true
        return [pscustomobject]@{
            Certificate = $stored[0]
            Machine = $false
            TemporaryThumbprints = @($temporaryThumbprints.ToArray())
        }
    } finally {
        if (-not $keepImportedCertificates) {
            foreach ($certificate in @(Get-ChildItem -Path "Cert:\CurrentUser\My" -ErrorAction SilentlyContinue)) {
                $thumbprint = ($certificate.Thumbprint -replace '\s', '').ToUpperInvariant()
                if (-not $before.ContainsKey($thumbprint) -and $pfxThumbprints.ContainsKey($thumbprint)) {
                    Remove-Item -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint) -Force -DeleteKey -ErrorAction SilentlyContinue
                }
            }
        }
        foreach ($certificate in $pfxCertificates) { $certificate.Dispose() }
        $securePassword.Dispose()
        $password = $null
    }
}

function Invoke-NativeSigner([string]$Executable, [string[]]$Arguments) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = @(& $Executable @Arguments 2>&1 | ForEach-Object { [string]$_ })
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0) {
        # Keep the tool's own last lines so a failed sign says why (certificate, timestamp server, ...).
        $detail = @($output | Where-Object { $_.Trim() } | Select-Object -Last 5) -join " | "
        if ($detail) { throw "Signing or verification command failed with exit code $exitCode. Last output: $detail" }
        throw "Signing or verification command failed with exit code $exitCode."
    }
}

$signTool = $null
$storeCertificate = $null
if ($CertThumbprint -or $PfxPath -or -not $AllowUntrustedTestCert) {
    $signTool = Find-SignTool
    if (-not $signTool) { throw "signtool.exe was not found on PATH or in Windows Kits 10 x64 folders." }
}
$temporaryPfxThumbprints = @()
if ($CertThumbprint) {
    $storeCertificate = Get-CodeSigningCertificate $CertThumbprint
} elseif ($PfxPath) {
    $storeCertificate = Import-PfxCodeSigningCertificate ([IO.Path]::GetFullPath($PfxPath))
    $temporaryPfxThumbprints = @($storeCertificate.TemporaryThumbprints)
}

$results = New-Object 'System.Collections.Generic.List[object]'
try {
foreach ($inputPath in $Path) {
    $file = [IO.Path]::GetFullPath($inputPath)
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "File to sign was not found: $file" }

    if ($CertThumbprint) {
        $arguments = @("sign", "/fd", "SHA256", "/sha1", $storeCertificate.Certificate.Thumbprint)
        if ($storeCertificate.Machine) { $arguments += "/sm" }
        if (-not $SkipTimestamp) { $arguments += @("/tr", $TimestampUrl, "/td", "SHA256") }
        $arguments += $file
        Invoke-NativeSigner $signTool $arguments
    } elseif ($PfxPath) {
        $arguments = @("sign", "/fd", "SHA256", "/sha1", $storeCertificate.Certificate.Thumbprint)
        if (-not $SkipTimestamp) { $arguments += @("/tr", $TimestampUrl, "/td", "SHA256") }
        $arguments += $file
        Invoke-NativeSigner $signTool $arguments
    } else {
        $tokens = @(Split-CommandLine $SignCommand)
        $hasFilePlaceholder = $false
        $customArguments = New-Object 'System.Collections.Generic.List[string]'
        foreach ($token in $tokens) {
            $updated = $token.Replace("{file}", $file)
            $updated = [regex]::Replace($updated, '(?<![A-Za-z0-9_])\$f(?![A-Za-z0-9_])', [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $file })
            if ($updated -ne $token) { $hasFilePlaceholder = $true }
            $updated = $updated.Replace("{timestampUrl}", $TimestampUrl)
            $customArguments.Add($updated)
        }
        if (-not $hasFilePlaceholder) { throw "The -SignCommand template must contain {file} or `$f." }
        $executable = $customArguments[0]
        $customArguments.RemoveAt(0)
        Invoke-NativeSigner $executable $customArguments.ToArray()
    }

    $signature = Get-AuthenticodeSignature -LiteralPath $file
    $status = [string]$signature.Status
    if (-not $signature.SignerCertificate -or $status -eq "NotSigned" -or $status -eq "HashMismatch") {
        throw "Authenticode signature verification failed for $file (status: $status)."
    }
    if ($AllowUntrustedTestCert) {
        if ($status -ne "Valid" -and $status -ne "UnknownError") {
            throw "The test signature is not cryptographically intact for $file (status: $status)."
        }
    } elseif ($status -ne "Valid") {
        throw "Authenticode signature verification failed for $file (status: $status)."
    }

    $timestamped = $null -ne $signature.TimeStamperCertificate
    if (-not $SkipTimestamp -and -not $timestamped) {
        throw "The signature for $file has no RFC-3161 timestamp."
    }
    if (-not $AllowUntrustedTestCert) { Invoke-NativeSigner $signTool @("verify", "/pa", "/all", $file) }

    $results.Add([pscustomobject][ordered]@{
        path = $file
        signed = $true
        status = $status
        publisher = $signature.SignerCertificate.Subject
        thumbprint = $signature.SignerCertificate.Thumbprint
        timestamped = [bool]$timestamped
    })
}
} finally {
    foreach ($thumbprint in $temporaryPfxThumbprints) {
        Remove-Item -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint) -Force -DeleteKey -ErrorAction SilentlyContinue
    }
}

if ($Json) {
    $jsonValue = if ($results.Count -eq 1) { $results[0] } else { @($results.ToArray()) }
    ConvertTo-Json -InputObject $jsonValue -Depth 4 -Compress
} else {
    foreach ($result in $results) {
        Write-Host ("Signed {0}: {1} ({2})" -f $result.path, $result.status, $result.thumbprint)
    }
}
