param(
    [string]$BridgeSdk='C:\Tools\android-sdk',
    [string]$BridgeJdk='C:\Tools\jdk17',
    [string]$BridgePython='C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Upscale Bridge\python\python.exe',
    [switch]$VerifyOnly
)
$ErrorActionPreference='Stop'
$env:JAVA_HOME=$BridgeJdk
$env:ANDROID_HOME=$BridgeSdk
$env:GRADLE_USER_HOME='C:\Tools\gradle-home'
$env:TEMP=Join-Path $PSScriptRoot '.build-temp'
$env:TMP=$env:TEMP
$BridgeOriginal=Join-Path $PSScriptRoot 'app\src\main\jniLibs\arm64-v8a\libavcodec.so'
$BridgeBackup=Join-Path $PSScriptRoot '.private\official-native\libavcodec.so'
$BridgePatched=Join-Path $PSScriptRoot 'native-ffmpeg\full-libs\libavcodec.so'
# One deliverable only: each build replaces it (no numbered copies of old builds).
$BridgeDelivery=Join-Path $PSScriptRoot 'Upscale Bridge.apk'
if(!(Test-Path -LiteralPath $BridgePatched)){throw 'Build and strip native-ffmpeg/full-libs/libavcodec.so first; see native-ffmpeg/README.md'}
if($VerifyOnly) {
    & (Join-Path $BridgeSdk 'build-tools\36.0.0\apksigner.bat') verify --verbose $BridgeDelivery
    if($LASTEXITCODE-ne0){throw 'Candidate signature verification failed'}
    & (Join-Path $BridgeSdk 'build-tools\36.0.0\zipalign.exe') -c -P 16 4 $BridgeDelivery
    if($LASTEXITCODE-ne0){throw 'Candidate native ZIP alignment check failed'}
    & $BridgePython (Join-Path $PSScriptRoot 'verify-candidate.py') --apk $BridgeDelivery --sdk $BridgeSdk
    if($LASTEXITCODE-ne0){throw 'Candidate package/native/source verification failed'}
    return
}
& (Join-Path $PSScriptRoot 'native-lsfg\build.ps1') -Sdk $BridgeSdk
if($LASTEXITCODE-ne0){throw 'Native LSFG/JNI build failed'}
$BridgeOriginalHash=(Get-FileHash -LiteralPath $BridgeOriginal).Hash
$BridgeSourceSnapshot=Join-Path $PSScriptRoot ('.private\candidate-source-'+[Guid]::NewGuid().ToString('N')+'.so')
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $BridgeBackup),$env:TEMP | Out-Null
if(Test-Path -LiteralPath $BridgeBackup) {
    if((Get-FileHash -LiteralPath $BridgeBackup).Hash-ne'403DF40505A0D43EC6FB160E08EC21785F0DA3CE5BB802B536CE790038598A57'){throw 'Official decoder backup changed; refusing to overwrite it'}
} else {
    if($BridgeOriginalHash-ne'403DF40505A0D43EC6FB160E08EC21785F0DA3CE5BB802B536CE790038598A57'){throw 'Official decoder backup is missing; restore it from the matching vendor APK before building'}
    Copy-Item -LiteralPath $BridgeOriginal -Destination $BridgeBackup
}
Copy-Item -LiteralPath $BridgeOriginal -Destination $BridgeSourceSnapshot
Push-Location -LiteralPath $PSScriptRoot
try {
    # Gradle's cached output directories can carry DOS readonly attributes.
    # JDK 17 then fails to remove stale generated classes on the next build.
    $BridgeBuildOutput=Join-Path $PSScriptRoot 'app\build'
    if(Test-Path -LiteralPath $BridgeBuildOutput) {
        Get-ChildItem -LiteralPath $BridgeBuildOutput -Recurse -Force | ForEach-Object {
            if($_.Attributes -band [IO.FileAttributes]::ReadOnly) {
                $_.Attributes=$_.Attributes -band (-bnot [IO.FileAttributes]::ReadOnly)
            }
        }
    }
    Copy-Item -LiteralPath $BridgePatched -Destination $BridgeOriginal -Force
    & '.\gradlew.bat' --no-daemon :app:assembleDefaultRelease :app:lintVitalDefaultRelease --console=plain
    if($LASTEXITCODE-ne0){throw "Candidate Gradle build failed ($LASTEXITCODE)"}
    $BridgeApk=Join-Path $PSScriptRoot 'app\build\outputs\apk\default\release\app-default-release.apk'
    Copy-Item -LiteralPath $BridgeApk -Destination $BridgeDelivery -Force
    & (Join-Path $BridgeSdk 'build-tools\36.0.0\apksigner.bat') verify --verbose $BridgeDelivery
    if($LASTEXITCODE-ne0){throw 'Candidate signature verification failed'}
    & (Join-Path $BridgeSdk 'build-tools\36.0.0\zipalign.exe') -c -P 16 4 $BridgeDelivery
    if($LASTEXITCODE-ne0){throw 'Candidate native ZIP alignment check failed'}
    & $BridgePython (Join-Path $PSScriptRoot 'verify-candidate.py') --apk $BridgeDelivery --sdk $BridgeSdk
    if($LASTEXITCODE-ne0){throw 'Candidate package/native/source verification failed'}
    Get-Item -LiteralPath $BridgeDelivery | Select-Object FullName,Length
    Get-FileHash -LiteralPath $BridgeDelivery | Select-Object Hash
} finally {
    Copy-Item -LiteralPath $BridgeSourceSnapshot -Destination $BridgeOriginal -Force
    Pop-Location
    if((Get-FileHash -LiteralPath $BridgeOriginal).Hash-ne$BridgeOriginalHash){throw 'Original JNI decoder restoration failed'}
    Remove-Item -LiteralPath $BridgeSourceSnapshot
}
