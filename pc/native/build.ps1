param([string]$VppZig='C:\Tools\zig\zig.exe')
$ErrorActionPreference='Stop'
$VppProject=Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$env:ZIG_GLOBAL_CACHE_DIR=Join-Path $VppProject '.private\vpp-build\zig-global'
$env:ZIG_LOCAL_CACHE_DIR=Join-Path $VppProject '.private\vpp-build\zig-local'
$env:TEMP=Join-Path $VppProject '.private\vpp-build\tmp'
$env:TMP=$env:TEMP
New-Item -ItemType Directory -Force -Path $env:ZIG_GLOBAL_CACHE_DIR,$env:ZIG_LOCAL_CACHE_DIR,$env:TEMP | Out-Null
& $VppZig c++ -target x86_64-windows-gnu -std=c++17 -O2 -o (Join-Path $PSScriptRoot 'vpp-export.exe') (Join-Path $PSScriptRoot 'vpp_export.cpp') -ld3d11 -ldxgi -lole32 -luuid
if($LASTEXITCODE-ne0){throw "Native VSR build failed ($LASTEXITCODE)"}
