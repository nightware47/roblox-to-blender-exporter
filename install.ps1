<#
.SYNOPSIS
    One-click Windows installer for Roblox -> Blender Hierarchy Exporter.
    Installs the Roblox Studio Local Plugin, the Blender 4.0+/5.x Add-on,
    and the silent native Windows Smart .obj Opener (so clicking a .obj waits for
    and opens its matching .blend instead of showing 'not a valid Blender file').
#>
param(
    [switch]$SkipObjAssociation
)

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

# 3. Install silent Windows Smart .obj Opener (per-user HKCU — no admin required)
$PinnedOtherApp = $null
if (-not $SkipObjAssociation) {
    $OpenerDstDir = Join-Path $env:LOCALAPPDATA "RobloxBlenderExporter"
    New-Item -ItemType Directory -Force -Path $OpenerDstDir | Out-Null

    Copy-Item -Force (Join-Path $RepoRoot "windows-opener\open_obj_in_blender.vbs") (Join-Path $OpenerDstDir "open_obj_in_blender.vbs")
    Copy-Item -Force (Join-Path $RepoRoot "windows-opener\open_obj_in_blender.py") (Join-Path $OpenerDstDir "open_obj_in_blender.py")
    Copy-Item -Force (Join-Path $RepoRoot "windows-opener\blender_startup_open_obj.py") (Join-Path $OpenerDstDir "blender_startup_open_obj.py")
    Copy-Item -Force (Join-Path $RepoRoot "windows-opener\RobloxObjOpener.cs") (Join-Path $OpenerDstDir "RobloxObjOpener.cs")
    Copy-Item -Force (Join-Path $RepoRoot "blender-addon\roblox_studio_bridge\converter.py") (Join-Path $OpenerDstDir "converter.py")

    # Compile tiny native zero-console WinExe launcher via Windows built-in .NET csc.exe
    # (appears natively in Windows 11 'Open With -> Choose another app -> Always'!)
    $CscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    $OpenerExe = Join-Path $OpenerDstDir "RobloxObjOpener.exe"
    $OpenerCs = Join-Path $OpenerDstDir "RobloxObjOpener.cs"
    $VbsPath = Join-Path $OpenerDstDir "open_obj_in_blender.vbs"
    $OpenCmd = "wscript.exe //B `"$VbsPath`" `"%1`""

    if (Test-Path $CscPath) {
        & $CscPath /nologo /target:winexe /optimize+ "/out:$OpenerExe" $OpenerCs | Out-Null
        if (($LASTEXITCODE -eq 0) -and (Test-Path $OpenerExe)) {
            $OpenCmd = "`"$OpenerExe`" `"%1`""
        }
    }

    # Back up existing obj_auto_file command once for clean rollback
    $AutoCmdKey = "HKCU:\Software\Classes\obj_auto_file\shell\open\command"
    $BackupFile = Join-Path $OpenerDstDir "prev_obj_command.txt"
    if ((Test-Path $AutoCmdKey) -and -not (Test-Path $BackupFile)) {
        $PrevVal = (Get-ItemProperty -Path $AutoCmdKey -ErrorAction SilentlyContinue).'(default)'
        if ($PrevVal -and ($PrevVal -notlike "*open_obj_in_blender.vbs*") -and ($PrevVal -notlike "*RobloxObjOpener.exe*")) {
            Set-Content -Path $BackupFile -Value $PrevVal -Encoding UTF8
        }
    }

    # Find blender.exe for .obj DefaultIcon so files keep a clean Blender icon
    $BlenderIcon = $null
    $IconCandidates = @(
        "C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"
    )
    if (Test-Path "C:\Program Files\Blender Foundation") {
        Get-ChildItem -Path "C:\Program Files\Blender Foundation" -Directory -Filter "Blender *" |
            Sort-Object Name -Descending |
            ForEach-Object { $IconCandidates += (Join-Path $_.FullName "blender.exe") }
    }
    foreach ($c in $IconCandidates) {
        if (Test-Path $c) { $BlenderIcon = "`"$c`",0"; break }
    }

    $AppDisplayName = "Blender (Roblox Smart OBJ Opener)"

    # Register dedicated ProgID + OpenWithProgids + Applications\RobloxObjOpener.exe (100% standard Windows 11 API)
    $ProgIdKey = "HKCU:\Software\Classes\RobloxBlenderObjOpener"
    New-Item -Path "$ProgIdKey\Application" -Force | Out-Null
    New-Item -Path "$ProgIdKey\shell\open\command" -Force | Out-Null
    Set-ItemProperty -Path $ProgIdKey -Name "(default)" -Value $AppDisplayName
    Set-ItemProperty -Path $ProgIdKey -Name "FriendlyTypeName" -Value "Wavefront OBJ ($AppDisplayName)"
    Set-ItemProperty -Path "$ProgIdKey\Application" -Name "ApplicationName" -Value $AppDisplayName
    Set-ItemProperty -Path "$ProgIdKey\Application" -Name "ApplicationDescription" -Value "Opens the matching .blend file once created, or imports .obj cleanly in Blender."
    Set-ItemProperty -Path "$ProgIdKey\shell\open" -Name "FriendlyAppName" -Value $AppDisplayName
    Set-ItemProperty -Path "$ProgIdKey\shell\open\command" -Name "(default)" -Value $OpenCmd
    if ($BlenderIcon) {
        New-Item -Path "$ProgIdKey\DefaultIcon" -Force | Out-Null
        Set-ItemProperty -Path "$ProgIdKey\DefaultIcon" -Name "(default)" -Value $BlenderIcon
        Set-ItemProperty -Path "$ProgIdKey\Application" -Name "ApplicationIcon" -Value $BlenderIcon
    }

    if (Test-Path $OpenerExe) {
        $AppExeKey = "HKCU:\Software\Classes\Applications\RobloxObjOpener.exe"
        New-Item -Path "$AppExeKey\shell\open\command" -Force | Out-Null
        New-Item -Path "$AppExeKey\SupportedTypes" -Force | Out-Null
        Set-ItemProperty -Path $AppExeKey -Name "FriendlyAppName" -Value $AppDisplayName
        Set-ItemProperty -Path "$AppExeKey\shell\open" -Name "FriendlyAppName" -Value $AppDisplayName
        Set-ItemProperty -Path "$AppExeKey\shell\open\command" -Name "(default)" -Value $OpenCmd
        Set-ItemProperty -Path "$AppExeKey\SupportedTypes" -Name ".obj" -Value ""
        if ($BlenderIcon) {
            New-Item -Path "$AppExeKey\DefaultIcon" -Force | Out-Null
            Set-ItemProperty -Path "$AppExeKey\DefaultIcon" -Name "(default)" -Value $BlenderIcon
        }
    }

    # Register HKCU .obj fallback & OpenWithProgids
    New-Item -Path "HKCU:\Software\Classes\.obj\OpenWithProgids" -Force | Out-Null
    Set-ItemProperty -Path "HKCU:\Software\Classes\.obj" -Name "(default)" -Value "RobloxBlenderObjOpener"
    Set-ItemProperty -Path "HKCU:\Software\Classes\.obj\OpenWithProgids" -Name "RobloxBlenderObjOpener" -Value ""

    New-Item -Path $AutoCmdKey -Force | Out-Null
    Set-ItemProperty -Path "HKCU:\Software\Classes\obj_auto_file" -Name "(default)" -Value $AppDisplayName
    Set-ItemProperty -Path $AutoCmdKey -Name "(default)" -Value $OpenCmd
    if ($BlenderIcon) {
        New-Item -Path "HKCU:\Software\Classes\obj_auto_file\DefaultIcon" -Force | Out-Null
        Set-ItemProperty -Path "HKCU:\Software\Classes\obj_auto_file\DefaultIcon" -Name "(default)" -Value $BlenderIcon
    }

    # Register right-click Explorer context menu entry on every .obj file
    $CtxKey = "HKCU:\Software\Classes\SystemFileAssociations\.obj\shell\OpenInBlenderSmart"
    $CtxCmdKey = "$CtxKey\command"
    New-Item -Path $CtxCmdKey -Force | Out-Null
    Set-ItemProperty -Path $CtxKey -Name "(default)" -Value "Open in Blender (.blend / Roblox Hierarchy)"
    if ($BlenderIcon) {
        Set-ItemProperty -Path $CtxKey -Name "Icon" -Value $BlenderIcon
    }
    Set-ItemProperty -Path $CtxCmdKey -Name "(default)" -Value $OpenCmd

    # Check if Windows 10/11 UserChoice / UserChoiceLatest currently pins .obj to another app
    $UclKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.obj\UserChoiceLatest\ProgId"
    $UcKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.obj\UserChoice"
    $CurProgId = (Get-ItemProperty -Path $UclKey -ErrorAction SilentlyContinue).ProgId
    if (-not $CurProgId) {
        $CurProgId = (Get-ItemProperty -Path $UcKey -ErrorAction SilentlyContinue).ProgId
    }
    if ($CurProgId -and ($CurProgId -ne "RobloxBlenderObjOpener") -and ($CurProgId -ne "Applications\RobloxObjOpener.exe")) {
        $PinnedOtherApp = $CurProgId
    }

    # Notify Windows Shell immediately (no reboot needed)
    try {
        Add-Type -Namespace "Win32Shell" -Name "NativeNotify" -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("shell32.dll")]
public static extern void SHChangeNotify(uint wEventId, uint uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);
"@ -ErrorAction SilentlyContinue
        [Win32Shell.NativeNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
    } catch {}

    Write-Host "[OK] Installed silent Windows Smart .obj Opener -> $OpenerDstDir" -ForegroundColor Green
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Open Blender -> Edit > Preferences > Add-ons -> enable 'Roblox Studio Hierarchy Exporter Bridge'."
Write-Host "  2. Open/reopen Roblox Studio -> Plugins tab -> 'Export to Blender' -> click 'Export Selected'."
Write-Host "  3. Click Allow once if Studio prompts for http://localhost:28847."
if ($PinnedOtherApp) {
    Write-Host "  4. [1-Time Windows Step] Windows currently pins .obj to '$PinnedOtherApp'." -ForegroundColor Yellow
    Write-Host "     To open .obj -> .blend on double-click, do this ONCE:" -ForegroundColor Yellow
    Write-Host "     Right-click any .obj -> Open with -> Choose another app -> 'Blender (Roblox Smart OBJ Opener)' -> Always." -ForegroundColor Yellow
    Write-Host "     (You can also right-click any .obj -> 'Open in Blender (.blend / Roblox Hierarchy)' right away.)" -ForegroundColor Yellow
} else {
    Write-Host "  4. Double-clicking any exported .obj in Explorer now waits for / opens its matching .blend automatically!"
}
