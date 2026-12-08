# Build an MSIX package from PyInstaller output on Windows.
#
# Run from PowerShell after:
#   python packaging\build.py
#
# The package installs only pcaid. It does not install Ollama and does not
# download models. Uninstalling the package leaves %USERPROFILE%\.pcaid and
# the Ollama model cache untouched.
#
# Signing requires a real code-signing certificate already installed in the
# current user's certificate store. Set:
#   $env:PCAID_WINDOWS_CERT_THUMBPRINT = "<certificate thumbprint>"
# The publisher in the manifest must exactly match the certificate subject.
# This script never accepts or prints a certificate password.
#
# Without a thumbprint the package is renamed with _UNSIGNED and is not a
# signed release artifact.
param(
    [string]$Version = "",
    [string]$Publisher = "CN=pcaid development",
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Dist = Join-Path $Root "dist"
$OutDir = Join-Path $Dist "packages"
$Layout = Join-Path $Root "build\msix-layout"

function Fail($Message) {
    Write-Error $Message
    exit 1
}

if (-not $Version) {
    $Version = & python -c "import tomllib,pathlib;print(tomllib.loads(pathlib.Path(r'$Root/pyproject.toml').read_text())['project']['version'])"
    if ($LASTEXITCODE -ne 0) { Fail "Could not read the version from pyproject.toml." }
}
# MSIX versions have four numeric parts.
$PackageVersion = ($Version -replace '[^0-9.].*$', '')
$Parts = @($PackageVersion.Split("."))
while ($Parts.Count -lt 4) { $Parts += "0" }
$PackageVersion = ($Parts[0..3] -join ".")

foreach ($App in @("pcaid", "pcaid-gui", "pcaid-model-admin")) {
    if (-not (Test-Path (Join-Path $Dist "$App\$App.exe"))) {
        Fail "dist\$App\$App.exe is missing. Run: python packaging\build.py"
    }
}

if (Test-Path $Layout) { Remove-Item -Recurse -Force $Layout }
New-Item -ItemType Directory -Force -Path $Layout | Out-Null
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# Sign the executable components first when a real certificate is configured.
# The MSIX signature covers the package, but Authenticode signatures on the
# executables let endpoint controls verify the inner binaries as well.
if ($env:PCAID_WINDOWS_CERT_THUMBPRINT) {
    $SignTool = Get-Command "signtool.exe" -ErrorAction SilentlyContinue
    if (-not $SignTool) { Fail "signtool.exe was not found; cannot sign the executables." }
    foreach ($App in @("pcaid", "pcaid-gui", "pcaid-model-admin")) {
        $Exe = Join-Path $Dist "$App\$App.exe"
        & $SignTool.Source sign /fd SHA256 /sha1 $env:PCAID_WINDOWS_CERT_THUMBPRINT /tr $TimestampUrl /td SHA256 $Exe
        if ($LASTEXITCODE -ne 0) { Fail "signtool sign failed for $Exe" }
        & $SignTool.Source verify /pa /all $Exe
        if ($LASTEXITCODE -ne 0) { Fail "signtool verify failed for $Exe" }
    }
}

foreach ($App in @("pcaid", "pcaid-gui", "pcaid-model-admin")) {
    Copy-Item -Recurse -Force (Join-Path $Dist $App) (Join-Path $Layout $App)
}
& python (Join-Path $Root "packaging\windows\make_assets.py") (Join-Path $Layout "Assets")
if ($LASTEXITCODE -ne 0) { Fail "Placeholder asset generation failed." }

$Manifest = Get-Content -Raw (Join-Path $Root "packaging\windows\AppxManifest.xml.in")
$Manifest = $Manifest.Replace("@VERSION@", $PackageVersion).Replace("@PUBLISHER@", $Publisher)
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $Layout "AppxManifest.xml"), $Manifest, $Utf8NoBom)

$MakeAppx = Get-Command "makeappx.exe" -ErrorAction SilentlyContinue
if (-not $MakeAppx) {
    Fail "makeappx.exe was not found. Install the Windows SDK (MakeAppx) or run on a Windows runner with the SDK."
}
$Msix = Join-Path $OutDir ("pcaid_{0}_x64.msix" -f $Version)
& $MakeAppx.Source pack /d $Layout /p $Msix /o
if ($LASTEXITCODE -ne 0) { Fail "MakeAppx failed." }

$Signed = $false
if ($env:PCAID_WINDOWS_CERT_THUMBPRINT) {
    $SignTool = Get-Command "signtool.exe" -ErrorAction SilentlyContinue
    if (-not $SignTool) { Fail "signtool.exe was not found; cannot sign the MSIX." }
    & $SignTool.Source sign /fd SHA256 /sha1 $env:PCAID_WINDOWS_CERT_THUMBPRINT /tr $TimestampUrl /td SHA256 $Msix
    if ($LASTEXITCODE -ne 0) { Fail "signtool sign failed." }
    & $SignTool.Source verify /pa $Msix
    if ($LASTEXITCODE -ne 0) { Fail "signtool verify failed." }
    $Signed = $true
} else {
    $Unsigned = $Msix -replace '\.msix$', '_UNSIGNED.msix'
    Move-Item -Force $Msix $Unsigned
    $Msix = $Unsigned
    @"
UNSIGNED DEVELOPMENT PACKAGE
No code-signing certificate thumbprint was configured.
This package is not a signed release artifact and requires developer mode
or a trusted test certificate to install.
"@ | Set-Content -Encoding UTF8 ($Msix + ".UNSIGNED.txt")
    Write-Warning "No signing certificate configured; artifact is labeled UNSIGNED."
}

(Get-FileHash -Algorithm SHA256 $Msix).Hash | Set-Content -Encoding ASCII ($Msix + ".sha256")
Write-Host "Created: $Msix"
Write-Host "Signed:  $Signed"
