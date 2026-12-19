param([string]$Source = 'research/mpv-lsfg-vk', [int]$Jobs = 12, [switch]$SetupOnly, [string]$Python = '')
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
$taskDeps=Join-Path $taskRoot '.private\toolchains\mpv-gpu-deps'
$taskPrefix=Join-Path $taskDeps 'sysroot\ucrt64'
$taskCompiler=Join-Path $taskRoot '.private\toolchains\llvm-mingw-20261020-ucrt-x86_64\bin'
# Any Python 3 works; Meson itself comes from .private\toolchains\mpv-gpu-deps\python.
$taskPython=$Python
if(!$taskPython){$taskPython=(@('C:\Tools\python\python.exe')+@(Get-Command python.exe -ErrorAction SilentlyContinue | ForEach-Object Source)) | Where-Object {Test-Path -LiteralPath $_} | Select-Object -First 1}
if(!$taskPython){throw 'Python 3 was not found. Pass its path with -Python.'}
$taskNinja='C:\Tools\android-sdk\cmake\3.31.6\bin\ninja.exe'
$taskBuild=Join-Path $taskRoot '.private\mpv-gpu-build'
$taskSource=Join-Path $taskRoot $Source
foreach($taskFile in @($taskPython,$taskNinja,(Join-Path $taskCompiler 'clang.exe'),(Join-Path $taskPrefix 'bin\pkgconf.exe'))){if(!(Test-Path -LiteralPath $taskFile)){throw "Missing prerequisite: $taskFile"}}
# Meson caches absolute source/build paths. Preserve an obsolete build instead of using it after relocation.
$taskOldInfo=Join-Path $taskBuild 'meson-info\meson-info.json'
if(Test-Path -LiteralPath $taskOldInfo){
    $taskRecorded=Get-Content -Raw -LiteralPath $taskOldInfo | ConvertFrom-Json
    if($taskRecorded.directories.source -ne $taskSource -or $taskRecorded.directories.build -ne $taskBuild){
        $taskPrivate=([IO.Path]::GetFullPath((Join-Path $taskRoot '.private'))).TrimEnd('\')+'\'
        $taskAbsoluteBuild=[IO.Path]::GetFullPath($taskBuild)
        $taskBackup=$taskAbsoluteBuild+'-relocated-'+(Get-Date -Format 'yyyyMMdd-HHmmss')
        if(!$taskAbsoluteBuild.StartsWith($taskPrivate,[StringComparison]::OrdinalIgnoreCase) -or !$taskBackup.StartsWith($taskPrivate,[StringComparison]::OrdinalIgnoreCase) -or (Split-Path -Leaf $taskAbsoluteBuild) -ne 'mpv-gpu-build'){throw 'Unsafe relocated build path'}
        Move-Item -LiteralPath $taskAbsoluteBuild -Destination $taskBackup
        Write-Output "Preserved old build at $taskBackup; configuring fresh absolute paths."
    }
}
New-Item -ItemType Directory -Path $taskBuild -Force | Out-Null
$env:PYTHONPATH=Join-Path $taskDeps 'python'
$env:PATH="$taskCompiler;$taskPrefix\bin;$(Split-Path $taskNinja);$env:PATH"
$env:PKG_CONFIG_LIBDIR="$taskPrefix\lib\pkgconfig;$taskPrefix\share\pkgconfig"
$env:PKG_CONFIG_PATH=$env:PKG_CONFIG_LIBDIR
$env:PKG_CONFIG=Join-Path $taskPrefix 'bin\pkgconf.exe'
$taskAsPosix={param($p) ($p -replace '\\','/')}
$taskNative=Join-Path $taskBuild 'native.ini'
@"
[binaries]
c = '$(&$taskAsPosix (Join-Path $taskCompiler 'clang.exe'))'
cpp = '$(&$taskAsPosix (Join-Path $taskCompiler 'clang++.exe'))'
ar = '$(&$taskAsPosix (Join-Path $taskCompiler 'llvm-ar.exe'))'
strip = '$(&$taskAsPosix (Join-Path $taskCompiler 'llvm-strip.exe'))'
windres = '$(&$taskAsPosix (Join-Path $taskCompiler 'llvm-windres.exe'))'
pkg-config = '$(&$taskAsPosix (Join-Path $taskPrefix 'bin\pkgconf.exe'))'
python3 = '$(&$taskAsPosix $taskPython)'
python = '$(&$taskAsPosix $taskPython)'
cmake = 'C:/Tools/android-sdk/cmake/3.31.6/bin/cmake.exe'
[built-in options]
c_args = ['-I$(&$taskAsPosix (Join-Path $taskPrefix 'include'))']
cpp_args = ['-I$(&$taskAsPosix (Join-Path $taskPrefix 'include'))']
c_link_args = ['-L$(&$taskAsPosix (Join-Path $taskPrefix 'lib'))']
cpp_link_args = ['-L$(&$taskAsPosix (Join-Path $taskPrefix 'lib'))']
[cmake]
CMAKE_MAKE_PROGRAM = '$(&$taskAsPosix $taskNinja)'
"@ | Set-Content -LiteralPath $taskNative -Encoding ascii
# Link the VS entry point to the actual existing PlayKit VSScript.dll.
$taskVsDef=Join-Path $taskBuild 'vsscript.def'
"LIBRARY VSScript.dll`nEXPORTS`ngetVSScriptAPI`n" | Set-Content -LiteralPath $taskVsDef -Encoding ascii
& (Join-Path $taskCompiler 'llvm-dlltool.exe') -m i386:x86-64 -d $taskVsDef -l (Join-Path $taskPrefix 'lib\libvsscript-playkit.dll.a')
if($LASTEXITCODE){throw 'VSScript import library generation failed'}
$taskHeaderPrefix=$taskPrefix.Replace('\','/')
@"
prefix=$taskHeaderPrefix
includedir=`${prefix}/include/vapoursynth
Name: vapoursynth
Description: PlayKit VapourSynth API headers
Version: 65
Cflags: -I`"$taskHeaderPrefix/include/vapoursynth`"
"@ | Set-Content -LiteralPath (Join-Path $taskPrefix 'lib\pkgconfig\vapoursynth.pc') -Encoding ascii
@"
prefix=$taskHeaderPrefix
includedir=`${prefix}/include/vapoursynth
libdir=`${prefix}/lib
Name: vapoursynth-script
Description: Existing PlayKit VSScript.dll API
Version: 65
Requires: vapoursynth
Libs: -L`"$taskHeaderPrefix/lib`" -lvsscript-playkit
Cflags: -I`"$taskHeaderPrefix/include/vapoursynth`"
"@ | Set-Content -LiteralPath (Join-Path $taskPrefix 'lib\pkgconfig\vapoursynth-script.pc') -Encoding ascii
$taskArgs=@('setup',$taskBuild,$taskSource,'--native-file',(&$taskAsPosix $taskNative),'--buildtype=release','--default-library=shared','-Dlibmpv=false','-Dgpl=true','-Dlua=luajit','-Djavascript=enabled','-Dvapoursynth=enabled','-Dvulkan=enabled','-Dd3d11=enabled','-Dshaderc=enabled','-Dspirv-cross=enabled','-Dcuda-hwaccel=enabled','-Dcuda-interop=enabled','-Dlibarchive=enabled','-Drubberband=enabled','-Dlcms2=enabled','-Djpeg=enabled','-Duchardet=enabled','-Dwin32-smtc=enabled','-Damf=enabled','-Ddvdnav=enabled','-Dtests=false')
if(Test-Path -LiteralPath (Join-Path $taskBuild 'build.ninja')){$taskArgs += @('--reconfigure','--clearcache')}
& $taskPython -m mesonbuild.mesonmain @taskArgs
if($LASTEXITCODE){throw 'MPV Meson setup failed'}
# Meson's build-options display string must use forward slashes on native Windows,
# and must not carry this PC's folders into a published mpv.exe.
$taskConfig=Join-Path $taskBuild 'config.h'
$taskConfigText=[IO.File]::ReadAllText($taskConfig)
$taskNormalizedConfig=[regex]::Replace($taskConfigText,'(?m)^#define CONFIGURATION .*$',{param($m) ($m.Value.Replace('\','/') -replace " ?'?--native-file=[^'`"]*'?",'')})
if($taskNormalizedConfig -ne $taskConfigText){[IO.File]::WriteAllText($taskConfig,$taskNormalizedConfig,[Text.UTF8Encoding]::new($false))}
if($SetupOnly){exit 0}
& $taskNinja -C $taskBuild -j $Jobs mpv.exe mpv.com
if($LASTEXITCODE){throw 'MPV candidate compilation failed'}
Write-Output "Built isolated candidate: $taskBuild\mpv.exe"





