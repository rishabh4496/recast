$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$temporaryRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
$workPath = Join-Path $temporaryRoot ("recast-insightface-cp312-" + [guid]::NewGuid().ToString("N"))
$pythonPath = Join-Path $workPath "venv\Scripts\python.exe"
$sourcePath = Join-Path $workPath "source"
$wheelPath = Join-Path $workPath "wheel"
$installPath = Join-Path $workPath "install"
$vendorPath = Join-Path $repoRoot "app\vendor\insightface-0.7.3-cp312-cp312-win_amd64.whl"
$expectedSourceHash = "f191f719612ebb37018f41936814500544cd0f86e6fcd676c023f354c668ddf7"
$priorInstallPath = $env:RECAST_INSIGHTFACE_INSTALL

function Invoke-Checked {
  param([string]$Executable, [string[]]$Arguments)
  & $Executable @Arguments
  if ($LASTEXITCODE -ne 0) {
    throw "Command failed with exit code ${LASTEXITCODE}: $Executable"
  }
}

try {
  $pythonLauncher = Get-Command py.exe -ErrorAction Stop
  $vswherePath = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
  if (-not (Test-Path -LiteralPath $vswherePath)) {
    throw "Visual Studio Build Tools were not found. Install the C++ x64 build tools and retry."
  }
  $vsRoot = & $vswherePath -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
  if ($LASTEXITCODE -ne 0 -or -not $vsRoot) {
    throw "Visual Studio C++ x64 build tools were not found."
  }
  $vcvars = Join-Path $vsRoot "VC\Auxiliary\Build\vcvars64.bat"
  if (-not (Test-Path -LiteralPath $vcvars)) {
    throw "The Visual Studio x64 compiler setup script is missing: $vcvars"
  }

  New-Item -ItemType Directory -Path $workPath, $sourcePath, $wheelPath | Out-Null
  Invoke-Checked $pythonLauncher.Source @("-3.12", "-m", "venv", (Join-Path $workPath "venv"))
  Invoke-Checked $pythonPath @("-m", "pip", "install", "--disable-pip-version-check",
    "setuptools==84.2.1", "wheel==0.45.1", "Cython==3.3.2", "numpy==1.26.4")
  Invoke-Checked $pythonPath @("-m", "pip", "download", "--disable-pip-version-check", "--no-deps",
    "--no-binary=:all:", "--no-build-isolation", "--dest", $sourcePath, "insightface==0.7.3")

  $sourceArchive = Get-Item -LiteralPath (Join-Path $sourcePath "insightface-0.7.3.tar.gz")
  $sourceHash = (Get-FileHash -LiteralPath $sourceArchive.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($sourceHash -ne $expectedSourceHash) {
    throw "InsightFace source hash mismatch: expected $expectedSourceHash, received $sourceHash"
  }

  $batchPath = Join-Path $workPath "build-wheel.cmd"
  $vswhereDirectory = Split-Path -Parent $vswherePath
  $batchLines = @(
    "@echo off",
    "set `"PATH=$vswhereDirectory;%PATH%`"",
    "set SOURCE_DATE_EPOCH=315532800",
    "call `"$vcvars`" >nul",
    "if errorlevel 1 exit /b %errorlevel%",
    "`"$pythonPath`" -m pip wheel --disable-pip-version-check --no-deps --no-build-isolation --wheel-dir `"$wheelPath`" `"$($sourceArchive.FullName)`"",
    "exit /b %errorlevel%"
  )
  Set-Content -LiteralPath $batchPath -Value $batchLines -Encoding ASCII
  Invoke-Checked (Join-Path $env:SystemRoot "System32\cmd.exe") @("/d", "/c", $batchPath)

  $builtWheel = Get-Item -LiteralPath (Join-Path $wheelPath "insightface-0.7.3-cp312-cp312-win_amd64.whl")
  Invoke-Checked $pythonPath @("-c", @"
import base64, csv, hashlib, io, os, sys, zipfile
path = sys.argv[1]
temporary = path + '.canonical'
with zipfile.ZipFile(path, 'r') as source, zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as target:
    for name in sorted(source.namelist()):
        original = source.getinfo(name)
        fixed = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
        fixed.create_system = original.create_system
        fixed.external_attr = original.external_attr
        fixed.compress_type = zipfile.ZIP_DEFLATED
        fixed.flag_bits = original.flag_bits
        target.writestr(fixed, source.read(name), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
os.replace(temporary, path)
"@, $builtWheel.FullName)
  Invoke-Checked $pythonPath @("-c", @"
import base64, csv, hashlib, io, sys, zipfile
wheel = sys.argv[1]
with zipfile.ZipFile(wheel) as archive:
    names = set(archive.namelist())
    tags = archive.read('insightface-0.7.3.dist-info/WHEEL').decode()
    record_path = 'insightface-0.7.3.dist-info/RECORD'
    rows = list(csv.reader(io.StringIO(archive.read(record_path).decode())))
    assert {row[0] for row in rows} == names, 'Wheel RECORD entries do not match archive files.'
    for name, digest, size in rows:
        if name == record_path:
            assert not digest and not size, 'Wheel RECORD must leave its own hash empty.'
            continue
        assert digest.startswith('sha256='), f'Unexpected wheel hash algorithm: {name}'
        actual = base64.urlsafe_b64encode(hashlib.sha256(archive.read(name)).digest()).decode().rstrip('=')
        assert digest.removeprefix('sha256=') == actual, f'Wheel RECORD hash mismatch: {name}'
        assert size == str(len(archive.read(name))), f'Wheel RECORD size mismatch: {name}'
    assert 'Tag: cp312-cp312-win_amd64' in tags, tags
    assert any(name.endswith('mesh_core_cython.cp312-win_amd64.pyd') for name in names)
    assert 'insightface/data/images/t1.jpg' in names
print('Wheel RECORD, tag, native extension, and InsightFace sample image verified.')
"@, $builtWheel.FullName)

  $wheelZip = Join-Path $workPath "wheel.zip"
  Copy-Item -LiteralPath $builtWheel.FullName -Destination $wheelZip
  Expand-Archive -LiteralPath $wheelZip -DestinationPath $installPath
  $env:RECAST_INSIGHTFACE_INSTALL = $installPath
  Invoke-Checked $pythonPath @("-c", @"
import glob, importlib.util, os
root = os.environ['RECAST_INSIGHTFACE_INSTALL']
extension = glob.glob(os.path.join(root, 'insightface', 'thirdparty', 'face3d', 'mesh', 'cython', 'mesh_core_cython*.pyd'))[0]
spec = importlib.util.spec_from_file_location('mesh_core_cython', extension)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print('CPython 3.12 native extension import passed:', extension)
"@)

  Copy-Item -LiteralPath $builtWheel.FullName -Destination $vendorPath -Force
  $builtHash = (Get-FileHash -LiteralPath $vendorPath -Algorithm SHA256).Hash.ToLowerInvariant()
  Write-Host "Verified source SHA-256: $sourceHash"
  Write-Host "Vendored wheel SHA-256: $builtHash"
  Write-Host "Updated: $vendorPath"
}
finally {
  if ($null -eq $priorInstallPath) {
    Remove-Item Env:RECAST_INSIGHTFACE_INSTALL -ErrorAction SilentlyContinue
  }
  else {
    $env:RECAST_INSIGHTFACE_INSTALL = $priorInstallPath
  }
  if (Test-Path -LiteralPath $workPath) {
    $resolvedWork = (Resolve-Path -LiteralPath $workPath).Path
    $resolvedTemporaryRoot = [System.IO.Path]::GetFullPath($temporaryRoot).TrimEnd('\') + '\'
    if (-not $resolvedWork.StartsWith($resolvedTemporaryRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
      throw "Refusing to clean a temporary path outside the system temp folder: $resolvedWork"
    }
    Remove-Item -LiteralPath $resolvedWork -Recurse -Force
  }
}
