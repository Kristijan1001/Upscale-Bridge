$ErrorActionPreference='Stop'
$env:PYTHONPATH=Join-Path $PSScriptRoot '.private\python'
$env:PATH='C:\Tools\android-sdk\cmake\3.31.6\bin;C:\Program Files\Git\usr\bin;'+$env:PATH
$env:TEMP=Join-Path $PSScriptRoot '.private\tmp'
$env:TMP=$env:TEMP
$BridgePython='C:\Users\Kristijan1001\AppData\Local\Programs\Python\Python313\python.exe'
$BridgeSource=(Join-Path $PSScriptRoot 'dav1d-362bc113').Replace('\','/')
$BridgeBuild=(Join-Path $PSScriptRoot 'build-dav1d').Replace('\','/')
$BridgePrefix=(Join-Path $PSScriptRoot 'prefix').Replace('\','/')
& $BridgePython -m mesonbuild.mesonmain setup $BridgeBuild $BridgeSource --cross-file (Join-Path $PSScriptRoot 'dav1d-cross.ini') --prefix $BridgePrefix -Denable_tests=false -Denable_tools=false -Dstack_alignment=16
if($LASTEXITCODE-ne0){throw 'dav1d configuration failed'}
& $BridgePython -m mesonbuild.mesonmain compile -C $BridgeBuild -j 12
if($LASTEXITCODE-ne0){throw 'dav1d build failed'}
& $BridgePython -m mesonbuild.mesonmain install -C $BridgeBuild
if($LASTEXITCODE-ne0){throw 'dav1d install into project prefix failed'}
