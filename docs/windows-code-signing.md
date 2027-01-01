# Windows code signing

Windows release scripts can sign the staged `Recast.exe`, the setup or patch executable, and the generated uninstaller. Unsigned developer builds remain the default. For public releases, use a stable production signing identity and timestamp every signature.

## Azure Artifact Signing (formerly Trusted Signing)

Microsoft's managed signing service is the simplest production setup when you do not already have an OV/EV certificate. Create an Artifact Signing account and certificate profile, complete Microsoft's identity validation, then install the Artifact Signing Client Tools and a supported Windows SDK SignTool. Configure the client metadata and Azure authentication as described in Microsoft's [signing integration guide](https://learn.microsoft.com/en-us/azure/trusted-signing/how-to-signing-integrations).

For this repository, use `-SignCommand` with a SignTool template. The template is parsed into an executable and argument list without running through a shell. Put `{file}` or `$f` where the file path belongs and `{timestampUrl}` where the timestamp URL belongs:

```powershell
$env:RECAST_SIGN_COMMAND = 'signtool.exe sign /fd SHA256 /tr "{timestampUrl}" /td SHA256 /dlib "C:\Program Files (x86)\Microsoft\ArtifactSigningClientTools\bin\Azure.CodeSigning.Dlib.dll" /dmdf "C:\signing\metadata.json" "{file}"'
$env:RECAST_SIGN_TIMESTAMP_URL = 'http://timestamp.acs.microsoft.com'
.packaging\windows\build_release_artifacts.ps1 -RequireSigning
```

The tool path, client DLL path, and metadata location depend on your machine. Keep the signing command and the same verified publisher identity for every release. Artifact Signing builds SmartScreen reputation over time; it does not guarantee that a brand-new download has zero SmartScreen prompts. Microsoft's [SmartScreen guidance](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation) explains current reputation behavior.

For a patch build, pass the same signing settings to `build_patch_artifacts.ps1 -RequireSigning`. The target staged `Recast.exe` is signed before the patch diff is calculated.

## OV/EV certificate store or PFX

With a code-signing certificate and private key installed in `Cert:\CurrentUser\My` or `Cert:\LocalMachine\My`, pass its thumbprint:

```powershell
.\packaging\windows\build_release_artifacts.ps1 -CertThumbprint '0123456789ABCDEF0123456789ABCDEF01234567' -RequireSigning
```

The build searches both certificate stores and requires the matching certificate to have a private key and the code-signing EKU. Certificates in the machine store are selected with SignTool's `/sm` option.

If the certificate is in a PFX file, read the password into a secure string and reveal it only into the current process environment immediately before starting the build:

```powershell
$securePassword = Read-Host 'PFX password' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
try {
    $env:RECAST_SIGN_PFX_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    .\packaging\windows\build_release_artifacts.ps1 -PfxPath 'C:\signing\recast.pfx' -RequireSigning
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    Remove-Item Env:\RECAST_SIGN_PFX_PASSWORD -ErrorAction SilentlyContinue
}
```

The password is not printed or included in the Inno Setup command line. SignTool needs the password while it loads the PFX, so it is passed to the short-lived signing process. Do not enable command tracing or transcript capture around a PFX signing run.

`sign_binary.ps1` also supports direct signing of one or more files:

```powershell
.\packaging\windows\sign_binary.ps1 -Path '.\Recast.exe' -CertThumbprint '0123456789ABCDEF0123456789ABCDEF01234567'
.\packaging\windows\sign_binary.ps1 -Path '.\Recast.exe' -SignCommand $env:RECAST_SIGN_COMMAND -TimestampUrl $env:RECAST_SIGN_TIMESTAMP_URL -Json
```

The default timestamp service is DigiCert RFC-3161 at `http://timestamp.digicert.com`. Set `-TimestampUrl` or `RECAST_SIGN_TIMESTAMP_URL` to override it. Signing fails if the timestamp operation fails or the resulting signature has no timestamp. `-SkipTimestamp` is accepted only with `-AllowUntrustedTestCert`, for offline local tests.

## Runtime update signer pinning

The Python update path can pin the signer of the installed `Recast.exe` with `RECAST_UPDATE_SIGNER_THUMBPRINT`. Set it to the normalized SHA-1 certificate thumbprint used by the release signing identity. The launcher now sets `RECAST_APP_ROOT` to the actual install directory for the backend, so signature checks can inspect `<RECAST_APP_ROOT>\Recast.exe` without trusting an inherited root path.

## Local self-signed verification

Use a temporary code-signing certificate only to check the signing workflow. This example copies the staged executable to a temporary folder, adds a short-lived certificate to the current user's personal store, and removes both in `finally`:

```powershell
$testRoot = Join-Path $env:TEMP ('recast-sign-test-' + [guid]::NewGuid().ToString('N'))
$cert = $null
New-Item -ItemType Directory -Path $testRoot | Out-Null
try {
    Copy-Item '.\packaging\out\Recast\Recast.exe' (Join-Path $testRoot 'Recast.exe')
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject 'CN=Recast Local Signing Test' `
        -CertStoreLocation 'Cert:\CurrentUser\My' `
        -KeyAlgorithm RSA `
        -KeyLength 2048 `
        -HashAlgorithm SHA256 `
        -NotAfter (Get-Date).AddDays(1)

    .\packaging\windows\sign_binary.ps1 `
        -Path (Join-Path $testRoot 'Recast.exe') `
        -CertThumbprint $cert.Thumbprint `
        -SkipTimestamp `
        -AllowUntrustedTestCert `
        -Json
} finally {
    if ($cert) { Remove-Item -LiteralPath (Join-Path 'Cert:\CurrentUser\My' $cert.Thumbprint) -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction SilentlyContinue
}
```

The test flags still require an Authenticode signature with an intact file hash and a signer certificate. They skip the trusted-chain SignTool check because the temporary self-signed certificate is intentionally untrusted. Never use a self-signed certificate for public releases.
