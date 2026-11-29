[CmdletBinding()]
param([string]$PlayKitRoot='C:\Library\General\Utilities\Programs\Media Programs\Media Player Video')
$ErrorActionPreference='Stop'
$taskProject=Split-Path -Parent $PSScriptRoot
$taskPackage=Join-Path $taskProject '.private\mpv-gpu-candidate'
$taskRoot=(Resolve-Path -LiteralPath $PlayKitRoot).Path
$taskBackup=Join-Path $taskProject ('.private\mpv-normal-upgrade-'+(Get-Date -Format 'yyyyMMdd-HHmmss'))
$taskPython='C:\Users\Kristijan1001\AppData\Local\Programs\Python\Python313\python.exe'
& $taskPython (Join-Path $PSScriptRoot 'verify-mpv-gpu-package.py') $taskPackage
if($LASTEXITCODE-ne0){throw 'Native MPV package verification failed'}
New-Item -ItemType Directory -Path $taskBackup -Force | Out-Null
$taskLegacy=Join-Path $taskRoot 'bridge-engine'
New-Item -ItemType Directory -Path $taskLegacy -Force | Out-Null
foreach($taskName in @('mpv.exe','mpv.com')) {
    $taskCurrent=Join-Path $taskRoot $taskName
    $taskPinned=Join-Path $taskLegacy $taskName
    if(!(Test-Path -LiteralPath $taskPinned)){Copy-Item -LiteralPath $taskCurrent -Destination $taskPinned}
    Copy-Item -LiteralPath $taskCurrent -Destination (Join-Path $taskBackup $taskName)
}
$taskManifest=Get-Content -Raw -LiteralPath (Join-Path $taskPackage 'BUILDINFO.json') | ConvertFrom-Json
foreach($taskRecord in $taskManifest.files) {
    $taskSource=Join-Path $taskPackage $taskRecord.name
    $taskTarget=Join-Path $taskRoot $taskRecord.name
    # Python's existing libffi ABI8 is retained. The final loader/startup check
    # verifies that this ABI satisfies the new MPV dependency graph too.
    if($taskRecord.name-eq'libffi-8.dll' -and (Test-Path -LiteralPath $taskTarget)){continue}
    if((Test-Path -LiteralPath $taskTarget) -and (Get-FileHash -LiteralPath $taskTarget -Algorithm SHA256).Hash -eq $taskRecord.sha256){continue}
    if(Test-Path -LiteralPath $taskTarget){
        if($taskRecord.name-notin@('mpv.exe','mpv.com')){Copy-Item -LiteralPath $taskTarget -Destination (Join-Path $taskBackup $taskRecord.name)}
    }
    Copy-Item -LiteralPath $taskSource -Destination $taskTarget -Force
}
$taskLicense=Join-Path $taskRoot 'native-lsfg-licenses'
New-Item -ItemType Directory -Path $taskLicense -Force | Out-Null
Get-ChildItem -LiteralPath (Join-Path $taskPackage 'licenses') | Copy-Item -Destination $taskLicense -Recurse -Force
Copy-Item -LiteralPath (Join-Path $taskPackage 'BUILDINFO.json') -Destination (Join-Path $taskRoot 'native-lsfg-BUILDINFO.json') -Force
$taskMenu=Join-Path $taskRoot 'portable_config\scripts\Custom_LSFG_3_1.lua'
Copy-Item -LiteralPath $taskMenu -Destination (Join-Path $taskBackup 'Custom_LSFG_3_1.lua')
Copy-Item -LiteralPath (Join-Path $taskProject 'pc\native\lsfg\playkit\Custom_LSFG_3_1.lua') -Destination $taskMenu -Force
# Integrate diagnostics into both existing PlayKit menus without replacing them.
foreach($taskInputName in @('input_uosc.conf','input_contextmenu_plus.conf')) {
    $taskInput=Join-Path $taskRoot ('portable_config\'+$taskInputName)
    if(!(Test-Path -LiteralPath $taskInput)){continue}
    $taskInputText=[IO.File]::ReadAllText($taskInput)
    if(!$taskInputText.Contains('# END JUB LSFG 3.1')){throw "LSFG menu anchor missing in $taskInputName"}
    Copy-Item -LiteralPath $taskInput -Destination (Join-Path $taskBackup $taskInputName)
    if(!$taskInputText.Contains('script-message jub-lsfg-stats ')) {
        $taskRows="#   script-message jub-lsfg-stats   #! Frame Interpolation > LSFG 3.1 > Status - show or hide`r`n#   script-message jub-lsfg-stats-reset   #! Frame Interpolation > LSFG 3.1 > Reset recent statistics`r`n"
        $taskInputText=$taskInputText.Replace('# END JUB LSFG 3.1',$taskRows+'# END JUB LSFG 3.1')
        [IO.File]::WriteAllText($taskInput,$taskInputText,[Text.UTF8Encoding]::new($false))
    }
}
# Keep normal auto-sync behavior while giving native LSFG its chosen clock.
$taskProfile=Join-Path $taskRoot 'portable_config\profiles.conf'
$taskProfileText=[IO.File]::ReadAllText($taskProfile)
$taskOldSync='profile-cond = p.container_fps>32 or (p.display_fps/p.container_fps)>3.2 or p.speed~=1'
$taskNewSync='profile-cond = not p["options/lsfg-enable"] and (p.container_fps>32 or (p.display_fps/p.container_fps)>3.2 or p.speed~=1)'
if($taskProfileText.Contains($taskOldSync)) {
    Copy-Item -LiteralPath $taskProfile -Destination (Join-Path $taskBackup 'profiles.conf')
    [IO.File]::WriteAllText($taskProfile,$taskProfileText.Replace($taskOldSync,$taskNewSync),[Text.UTF8Encoding]::new($false))
} elseif(!$taskProfileText.Contains($taskNewSync)) {
    throw 'Auto-sync profile changed; review its LSFG condition before deployment'
}
# Record hashes of the files actually deployed, including retained libffi.
$taskManifest | Add-Member -NotePropertyName installedAsNormalMpv -NotePropertyValue $true -Force
$taskManifest | Add-Member -NotePropertyName bridgeWorker -NotePropertyValue 'bridge-engine/mpv.exe' -Force
$taskRetained=$taskManifest.files | Where-Object {$_.name-eq'libffi-8.dll'}
if($taskRetained){$taskRetained.sha256=(Get-FileHash -LiteralPath (Join-Path $taskRoot 'libffi-8.dll') -Algorithm SHA256).Hash.ToLowerInvariant();$taskRetained.bytes=(Get-Item -LiteralPath (Join-Path $taskRoot 'libffi-8.dll')).Length}
$taskManifest.bytes=($taskManifest.files | Measure-Object -Property bytes -Sum).Sum
$taskManifest | ConvertTo-Json -Depth 24 | Set-Content -LiteralPath (Join-Path $taskRoot 'native-lsfg-BUILDINFO.json') -Encoding utf8
foreach($taskExtra in @('MPV LSFG.exe','MPV LSFG.lnk')) {
    $taskPath=Join-Path $taskRoot $taskExtra
    if(Test-Path -LiteralPath $taskPath){Move-Item -LiteralPath $taskPath -Destination (Join-Path $taskBackup $taskExtra)}
}
# Retire only the isolated runtime this task installed. Verify both absolute
# directories before this directory move; source media/config is not involved.
$taskOldRuntime=Join-Path $taskRoot 'lsfg-native'
if(Test-Path -LiteralPath $taskOldRuntime) {
    $taskResolved=(Resolve-Path -LiteralPath $taskOldRuntime).Path
    $taskResolvedBackup=(Resolve-Path -LiteralPath $taskBackup).Path
    if($taskResolved-ne(Join-Path $taskRoot 'lsfg-native') -or !$taskResolvedBackup.StartsWith((Join-Path $taskProject '.private\'),[StringComparison]::OrdinalIgnoreCase)){throw 'Candidate archive paths were not verified'}
    Move-Item -LiteralPath $taskResolved -Destination (Join-Path $taskResolvedBackup 'isolated-runtime')
}
Write-Output "Native GPU LSFG is installed in normal MPV: $taskRoot\mpv.exe"
Write-Output "Original bridge engine: $taskLegacy\mpv.exe"
Write-Output "Backup: $taskBackup"