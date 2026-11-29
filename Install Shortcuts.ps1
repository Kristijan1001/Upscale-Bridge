[CmdletBinding()]
param(
    [switch]$Desktop,
    [switch]$StartMenu
)

$ErrorActionPreference = 'Stop'
$bridgeRoot = $PSScriptRoot
$bridgeIcon = Join-Path $bridgeRoot 'assets\upscale-bridge.ico'
$bridgeEntry = Join-Path $bridgeRoot 'Upscale Bridge.exe'
if (-not (Test-Path -LiteralPath $bridgeEntry -PathType Leaf)) {
    & (Join-Path $bridgeRoot 'tools\Build Launcher.ps1')
}
if (-not ('UpscaleBridge.ShortcutIdentity' -as [type])) {
    Add-Type -Path (Join-Path $bridgeRoot 'tools\ShortcutIdentity.cs')
}
foreach ($bridgeFile in @($bridgeIcon, $bridgeEntry)) {
    if (-not (Test-Path -LiteralPath $bridgeFile -PathType Leaf)) {
        throw "A required Upscale Bridge launcher file is missing: $bridgeFile"
    }
}

$bridgeDestinations = @($bridgeRoot)
if ($Desktop) {
    $bridgeDestinations += [Environment]::GetFolderPath('Desktop')
}
if ($StartMenu) {
    $bridgeDestinations += Join-Path ([Environment]::GetFolderPath('Programs')) 'Upscale Bridge'
}
$bridgeShell = New-Object -ComObject WScript.Shell
try {
    foreach ($bridgeDestination in ($bridgeDestinations | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $bridgeDestination -PathType Container)) {
            New-Item -ItemType Directory -Path $bridgeDestination -Force | Out-Null
        }
        foreach ($bridgeAction in @(
            @{Name = 'Upscale Bridge'; Arguments = ''; Description = 'Start in the tray, or show the running PC engine'},
            @{Name = 'Upscale Bridge Settings'; Arguments = ' --settings'; Description = 'Open PC settings and tablet pairing'}
        )) {
            $bridgeShortcutPath = Join-Path $bridgeDestination ($bridgeAction.Name + '.lnk')
            $bridgeShortcut = $bridgeShell.CreateShortcut($bridgeShortcutPath)
            $bridgeShortcut.TargetPath = $bridgeEntry
            $bridgeShortcut.Arguments = $bridgeAction.Arguments.Trim()
            $bridgeShortcut.WorkingDirectory = $bridgeRoot
            $bridgeShortcut.IconLocation = $bridgeIcon + ',0'
            # The app decides whether to stay in the tray. A shell-level
            # minimized startup would also minimize the Settings shortcut.
            $bridgeShortcut.WindowStyle = 1
            $bridgeShortcut.Description = $bridgeAction.Description
            $bridgeShortcut.Save()
            [UpscaleBridge.ShortcutIdentity]::SetAppId($bridgeShortcutPath, 'Kristijan1001.UpscaleBridge')
            Write-Output $bridgeShortcutPath
            [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($bridgeShortcut)
        }
    }
}
finally {
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($bridgeShell)
}
