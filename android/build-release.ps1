param(
    [string]$BridgeSdk='C:\Tools\android-sdk',
    [string]$BridgeJdk='C:\Tools\jdk17',
    [string]$BridgePython='C:\Users\Kristijan1001\AppData\Local\Programs\Python\Python313\python.exe'
)
$ErrorActionPreference='Stop'
# Both delivery names use the same proven decoder and package checks.
& (Join-Path $PSScriptRoot 'build-candidate.ps1') -BridgeSdk $BridgeSdk -BridgeJdk $BridgeJdk -BridgePython $BridgePython
$BridgeCandidate=Join-Path $PSScriptRoot 'Upscale Bridge Candidate.apk'
$BridgeDelivery=Join-Path $PSScriptRoot 'Upscale Bridge.apk'
if(Test-Path -LiteralPath $BridgeDelivery) {
    $BridgeBadging=(& (Join-Path $BridgeSdk 'build-tools\36.0.0\aapt.exe') dump badging $BridgeDelivery) -join "`n"
    if($LASTEXITCODE -ne 0){throw 'Cannot identify the previous delivery APK'}
    $BridgeVersion=[regex]::Match($BridgeBadging,"versionCode='([0-9]+)'").Groups[1].Value
    if(!$BridgeVersion){throw 'Previous delivery has no versionCode'}
    $BridgeOldHash=(Get-FileHash -LiteralPath $BridgeDelivery).Hash
    $BridgeArchive=Join-Path $PSScriptRoot "Upscale Bridge $BridgeVersion.apk"
    if((Test-Path -LiteralPath $BridgeArchive) -and (Get-FileHash -LiteralPath $BridgeArchive).Hash -ne $BridgeOldHash) {
        $BridgeArchive=Join-Path $PSScriptRoot "Upscale Bridge $BridgeVersion $($BridgeOldHash.Substring(0,12)).apk"
    }
    if(!(Test-Path -LiteralPath $BridgeArchive)){Copy-Item -LiteralPath $BridgeDelivery -Destination $BridgeArchive}
}
Copy-Item -LiteralPath $BridgeCandidate -Destination $BridgeDelivery -Force
if((Get-FileHash -LiteralPath $BridgeCandidate).Hash -ne (Get-FileHash -LiteralPath $BridgeDelivery).Hash) {
    throw 'Delivery APK differs from the verified candidate'
}
& $BridgePython (Join-Path $PSScriptRoot 'verify-candidate.py') --apk $BridgeDelivery --sdk $BridgeSdk --report (Join-Path $PSScriptRoot 'BUILDINFO.json')
if($LASTEXITCODE -ne 0){throw 'Delivery artifact verification failed'}
Get-Item -LiteralPath $BridgeDelivery | Select-Object FullName,Length
