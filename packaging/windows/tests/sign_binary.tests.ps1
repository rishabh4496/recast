$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "..\sign_binary.ps1"
$work = Join-Path $env:TEMP ("recast-sign-test-" + [Guid]::NewGuid().ToString("N"))
$cert = $null
$thumbprint = $null
$signatureCertificate = $null
$previousPath = $env:PATH
$previousArgsPath = [Environment]::GetEnvironmentVariable("RECAST_SIGNTOOL_TEST_ARGS")
$previousSignatureFunction = Get-Item Function:\Get-AuthenticodeSignature -ErrorAction SilentlyContinue
$pfxPassword = "Recast temporary signing test only"
$previousPassword = [Environment]::GetEnvironmentVariable("RECAST_SIGN_PFX_PASSWORD")
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $cert = New-SelfSignedCertificate -Subject "CN=Recast temporary PFX signing test" `
        -Type CodeSigningCert -KeyAlgorithm RSA -KeyLength 2048 -HashAlgorithm SHA256 `
        -KeyExportPolicy Exportable -CertStoreLocation "Cert:\CurrentUser\My" `
        -NotAfter (Get-Date).AddDays(2)
    $thumbprint = $cert.Thumbprint
    $signatureCertificate = $cert
    $securePassword = ConvertTo-SecureString -String $pfxPassword -AsPlainText -Force
    $pfx = Join-Path $work "throwaway.pfx"
    Export-PfxCertificate -Cert $cert -FilePath $pfx -Password $securePassword | Out-Null
    Remove-Item -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint) -Force -DeleteKey
    $cert = $null

    $target = Join-Path $work "throwaway.exe"
    Set-Content -LiteralPath $target -Value "test file" -NoNewline
    $signerFolder = Join-Path $work "signer"
    New-Item -ItemType Directory -Path $signerFolder | Out-Null
    $stubSource = Join-Path $work "SignToolStub.cs"
    $stubCode = @(
        'using System;',
        'using System.IO;',
        'internal static class SignToolStub {',
        '    private static int Main(string[] args) {',
        '        File.WriteAllText(Environment.GetEnvironmentVariable("RECAST_SIGNTOOL_TEST_ARGS"), String.Join("\n", args));',
        '        return 0;',
        '    }',
        '}'
    )
    Set-Content -LiteralPath $stubSource -Value $stubCode -Encoding ASCII
    $fakeSignTool = Join-Path $signerFolder "signtool.exe"
    $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    & $csc /nologo "/out:$fakeSignTool" $stubSource
    if ($LASTEXITCODE -ne 0) { throw "The test SignTool stub did not compile." }
    $signToolArgs = Join-Path $work "signtool-args.txt"
    $env:PATH = $signerFolder + ";" + $previousPath
    [Environment]::SetEnvironmentVariable("RECAST_SIGNTOOL_TEST_ARGS", $signToolArgs, "Process")
    [Environment]::SetEnvironmentVariable("RECAST_SIGN_PFX_PASSWORD", $pfxPassword, "Process")
    function global:Get-AuthenticodeSignature {
        param([string]$LiteralPath)
        return [pscustomobject]@{
            Status = "UnknownError"
            SignerCertificate = $global:RecastPfxTestSignatureCertificate
            TimeStamperCertificate = $null
        }
    }
    $global:RecastPfxTestSignatureCertificate = $signatureCertificate
    & $script -Path $target -PfxPath $pfx -SkipTimestamp -AllowUntrustedTestCert
    $argumentsText = Get-Content -LiteralPath $signToolArgs -Raw
    if ($argumentsText.Contains($pfxPassword) -or $argumentsText.Contains("/p")) {
        throw "The PFX password or PFX password switch reached the signtool command line."
    }
    if (-not $argumentsText.Contains("/sha1") -or -not $argumentsText.Contains($thumbprint)) {
        throw "PFX signing did not select the imported certificate by thumbprint."
    }
    if (Get-Item -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint) -ErrorAction SilentlyContinue) {
        throw "The temporary PFX certificate remained installed in CurrentUser\My after signing."
    }
    Write-Output "PASS PFX password stays out of signtool arguments and temporary certificate is removed."
} finally {
    [Environment]::SetEnvironmentVariable("RECAST_SIGN_PFX_PASSWORD", $previousPassword, "Process")
    [Environment]::SetEnvironmentVariable("RECAST_SIGNTOOL_TEST_ARGS", $previousArgsPath, "Process")
    $env:PATH = $previousPath
    Remove-Item Function:\Get-AuthenticodeSignature -ErrorAction SilentlyContinue
    if ($previousSignatureFunction) { Set-Item Function:\Get-AuthenticodeSignature -Value $previousSignatureFunction.ScriptBlock }
    Remove-Variable RecastPfxTestSignatureCertificate -Scope Global -ErrorAction SilentlyContinue
    if ($thumbprint -and (Test-Path -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint))) {
        Remove-Item -LiteralPath ("Cert:\CurrentUser\My\" + $thumbprint) -Force -ErrorAction SilentlyContinue
    }
    if ($cert) { Remove-Item -LiteralPath ("Cert:\CurrentUser\My\" + $cert.Thumbprint) -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
}
