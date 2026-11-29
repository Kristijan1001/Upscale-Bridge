[CmdletBinding()]
param(
    [string]$Sdk='C:\Tools\android-sdk',
    # CMake build trees are tied to their source path; keep them with the other
    # tool caches so moving this project never strands an unusable cache.
    [string]$BuildRoot='C:\Tools\caches\upscale-bridge-android-native'
)
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$taskCmake=Join-Path $Sdk 'cmake\3.31.6\bin\cmake.exe'
$taskNinja=Join-Path $Sdk 'cmake\3.31.6\bin\ninja.exe'
$taskNdk=Join-Path $Sdk 'ndk\28.2.13676358'
$taskSource=Join-Path $taskRoot 'android\native-lsfg'
$taskSidecar=Join-Path $BuildRoot 'android-lsfg-build'
$taskJni=Join-Path $BuildRoot 'android-jni-build'
foreach($taskBuild in @(@{Path=$taskSidecar;Api=29;Target='jub_local_lsfg'},@{Path=$taskJni;Api=23;Target='player'})) {
    & $taskCmake -S $taskSource -B $taskBuild.Path -G Ninja "-DCMAKE_TOOLCHAIN_FILE=$taskNdk\build\cmake\android.toolchain.cmake" -DANDROID_ABI=arm64-v8a "-DANDROID_PLATFORM=android-$($taskBuild.Api)" -DANDROID_STL=c++_static -DCMAKE_BUILD_TYPE=Release "-DCMAKE_MAKE_PROGRAM=$taskNinja"
    if($LASTEXITCODE-ne0){throw 'Native LSFG configuration failed'}
    & $taskCmake --build $taskBuild.Path --target $taskBuild.Target -j 6
    if($LASTEXITCODE-ne0){throw 'Native LSFG build failed'}
}
$taskDestination=Join-Path $taskRoot 'android\app\src\main\jniLibs\arm64-v8a'
$taskBackup=Join-Path $taskRoot 'android\.private\official-native\libplayer.so'
$taskPlayer=Join-Path $taskDestination 'libplayer.so'
if(!(Test-Path -LiteralPath $taskBackup)){Copy-Item -LiteralPath $taskPlayer -Destination $taskBackup}
$taskStrip=Join-Path $taskNdk 'toolchains\llvm\prebuilt\windows-x86_64\bin\llvm-strip.exe'
foreach($taskFile in @(@{Source=(Join-Path $taskSidecar 'libjub_local_lsfg.so');Name='libjub_local_lsfg.so'},@{Source=(Join-Path $taskJni 'libplayer.so');Name='libplayer.so'})) {
    & $taskStrip --strip-unneeded -o "$taskDestination\$($taskFile.Name)" $taskFile.Source
    if($LASTEXITCODE-ne0){throw 'Native stripping failed'}
}
Get-Item -LiteralPath (Join-Path $taskDestination 'libjub_local_lsfg.so'),$taskPlayer | Select-Object Name,Length