# Create a desktop shortcut for an installed pcaid MSIX package.
#
# MSIX provides the Start menu entry automatically. Windows does not let an
# MSIX package create an arbitrary desktop shortcut during installation, so a
# deployment tool can run this as the signed-in user after the package is
# installed. It creates a normal .lnk to the package's AppsFolder identity and
# never elevates or changes package contents.
param(
    [string]$ShortcutName = "pcaid",
    [string]$PackageName = "PCAID.LocalTroubleshooting"
)
$ErrorActionPreference = "Stop"
$Package = Get-AppxPackage -Name $PackageName
if (-not $Package) {
    Write-Error "The pcaid MSIX package ($PackageName) is not installed for this user."
    exit 1
}
$Shell = New-Object -ComObject WScript.Shell
$Desktop = [Environment]::GetFolderPath("Desktop")
$Path = Join-Path $Desktop ($ShortcutName + ".lnk")
$Shortcut = $Shell.CreateShortcut($Path)
$Shortcut.TargetPath = "shell:AppsFolder\$($Package.PackageFamilyName)!PCAID"
$Shortcut.Description = "pcaid local PC troubleshooting"
$Shortcut.Save()
Write-Host "Created: $Path"
