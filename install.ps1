<#
.SYNOPSIS
    One-click Windows installer for Roblox -> Blender Hierarchy Exporter.
    Installs the Roblox Studio Local Plugin and the Blender 4.0+/5.x Add-on.
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== Roblox -> Blender Hierarchy Exporter Installer ===" -ForegroundColor Cyan

# 1. Install Roblox Studio Local Plugin
$StudioPluginsDir = Join-Path $env:LOCALAPPDATA "Roblox\Plugins"
New-Item -ItemType Directory -Force -Path $StudioPluginsDir | Out-Null
$PluginSrc = Join-Path $RepoRoot "studio-plugin\RobloxBlenderExporter.rbxmx"
$PluginDst = Join-Path $StudioPluginsDir "RobloxBlenderExporter.rbxmx"
Copy-Item -Force $PluginSrc $PluginDst
Write-Host "[OK] Installed Roblox Studio plugin -> $PluginDst" -ForegroundColor Green

# 2. Install Blender Add-on for all installed Blender 4.x / 5.x versions
$BlenderBase = Join-Path $env:APPDATA "Blender Foundation\Blender"
$AddonSrcDir = Join-Path $RepoRoot "blender-addon\roblox_studio_bridge"
$InstalledCount = 0

if (Test-Path $BlenderBase) {
    $VersionDirs = Get-ChildItem -Path $BlenderBase -Directory | Where-Object { $_.Name -match '^[45]\.\d+$' }
    foreach ($vDir in $VersionDirs) {
        $AddonsDir = Join-Path $vDir.FullName "scripts\addons"
        New-Item -ItemType Directory -Force -Path $AddonsDir | Out-Null

        # Remove legacy single-file install if present to avoid module shadowing
        $LegacyFile = Join-Path $AddonsDir "roblox_studio_bridge.py"
        if (Test-Path $LegacyFile) {
            Remove-Item -Force $LegacyFile
        }

        $DstDir = Join-Path $AddonsDir "roblox_studio_bridge"
        if (Test-Path $DstDir) {
            Remove-Item -Recurse -Force $DstDir
        }
        Copy-Item -Recurse -Force $AddonSrcDir $DstDir
        Write-Host "[OK] Installed Blender $($vDir.Name) add-on -> $DstDir" -ForegroundColor Green
        $InstalledCount++
    }
}

if ($InstalledCount -eq 0) {
    Write-Host "[INFO] No Blender 4.x/5.x config folder detected yet." -ForegroundColor Yellow
    Write-Host "       Install manually in Blender: Edit > Preferences > Add-ons > Install from Disk -> dist\roblox_studio_bridge.zip" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Open Blender -> Edit > Preferences > Add-ons -> enable 'Roblox Studio Hierarchy Exporter Bridge'."
Write-Host "  2. Open/reopen Roblox Studio -> Plugins tab -> 'Export to Blender' -> click 'Export Selected'."
Write-Host "  3. Click Allow once if Studio prompts for http://localhost:28847."
