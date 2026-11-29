param(
    [string]$PlayKitRoot='C:\Library\General\Utilities\Programs\Media Programs\Media Player Video'
)
$ErrorActionPreference='Stop'
$taskProject=Split-Path -Parent $PSScriptRoot
$taskAssets=Join-Path $taskProject 'pc\native\lsfg\playkit'
$taskDestination=(Resolve-Path -LiteralPath $PlayKitRoot).Path
if(!(Test-Path -LiteralPath (Join-Path $taskDestination 'mpv.exe'))) {throw 'PlayKit MPV was not found'}
foreach($taskName in @('jub_lsfg.py','jub_lsfg_host.dll','LSFG_3_1_x2.vpy','LSFG_3_1_x3.vpy','LSFG_3_1_x4.vpy','Custom_LSFG_3_1.lua')) {
    if(!(Test-Path -LiteralPath (Join-Path $taskAssets $taskName))) {throw "Missing build asset: $taskName"}
}
$taskBackup=Join-Path $taskProject ('.private\playkit-lsfg-backup-'+(Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $taskBackup -Force | Out-Null
$taskMenuLines=@'
# BEGIN JUB LSFG 3.1
#   script-message jub-lsfg-mode 1   #! Frame Interpolation > LSFG 3.1 > x1 - Off (original FPS)
#   script-message jub-lsfg-mode 2   #! Frame Interpolation > LSFG 3.1 > x2 - Frame generation
#   script-message jub-lsfg-mode 3   #! Frame Interpolation > LSFG 3.1 > x3 - Frame generation
#   script-message jub-lsfg-mode 4   #! Frame Interpolation > LSFG 3.1 > x4 - Frame generation
#   script-message jub-lsfg-stats    #! Frame Interpolation > LSFG 3.1 > Status / Close status
#   script-message jub-lsfg-stats-reset    #! Frame Interpolation > LSFG 3.1 > Reset recent statistics
# END JUB LSFG 3.1
'@
foreach($taskMenu in @('input_uosc.conf','input_contextmenu_plus.conf')) {
    $taskPath=Join-Path $taskDestination ('portable_config\'+$taskMenu)
    if(!(Test-Path -LiteralPath $taskPath)){continue}
    Copy-Item -LiteralPath $taskPath -Destination (Join-Path $taskBackup $taskMenu)
    $taskText=[IO.File]::ReadAllText($taskPath)
    $taskText=[regex]::Replace($taskText,'(?ms)^# BEGIN JUB LSFG 3\.1\r?\n.*?^# END JUB LSFG 3\.1\r?\n?','')
    $taskText=$taskText.TrimEnd()+"`r`n`r`n"+($taskMenuLines -replace "`r?`n","`r`n")+"`r`n"
    [IO.File]::WriteAllText($taskPath,$taskText,[Text.UTF8Encoding]::new($false))
}
$taskFrameRoot=Join-Path $taskDestination 'portable_config\vs\FrameInterpolation'
$taskNativeRoot=Join-Path $taskFrameRoot 'LSFG'
New-Item -ItemType Directory -Path $taskNativeRoot -Force | Out-Null
foreach($taskName in @('jub_lsfg.py','jub_lsfg_host.dll')) {
    $taskPath=Join-Path $taskNativeRoot $taskName
    if(Test-Path -LiteralPath $taskPath){Copy-Item -LiteralPath $taskPath -Destination (Join-Path $taskBackup $taskName)}
    Copy-Item -LiteralPath (Join-Path $taskAssets $taskName) -Destination $taskPath -Force
}
foreach($taskMode in @(2,3,4)) {
    $taskName="LSFG_3_1_x$taskMode.vpy"
    $taskPath=Join-Path $taskFrameRoot $taskName
    if(Test-Path -LiteralPath $taskPath){Copy-Item -LiteralPath $taskPath -Destination (Join-Path $taskBackup $taskName)}
    Copy-Item -LiteralPath (Join-Path $taskAssets $taskName) -Destination $taskPath -Force
}
$taskLua=Join-Path $taskDestination 'portable_config\scripts\Custom_LSFG_3_1.lua'
if(Test-Path -LiteralPath $taskLua){Copy-Item -LiteralPath $taskLua -Destination (Join-Path $taskBackup 'Custom_LSFG_3_1.lua')}
Copy-Item -LiteralPath (Join-Path $taskAssets 'Custom_LSFG_3_1.lua') -Destination $taskLua -Force
Copy-Item -LiteralPath (Join-Path $taskProject 'research\lsfg-vk-windows\LICENSE.md') -Destination (Join-Path $taskNativeRoot 'LICENSE.GPL3.md') -Force
Copy-Item -LiteralPath (Join-Path $taskProject 'pc\native\lsfg\README.md') -Destination (Join-Path $taskNativeRoot 'README.md') -Force
Write-Output "LSFG installed in $taskNativeRoot"
Write-Output "Existing menu backup: $taskBackup"
Write-Output 'Reopen desktop MPV to load the new Lua menu handler.'
