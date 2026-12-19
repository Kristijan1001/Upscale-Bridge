param(
    [string]$Compiler='',
    [string]$VulkanHeaders='',
    [string]$CMakeBin='C:\Tools\android-sdk\cmake\3.31.6\bin'
)
$ErrorActionPreference='Stop'
$taskProject=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\..')).Path
if(!$Compiler){$Compiler=Join-Path $taskProject '.private\toolchains\llvm-mingw-20261020-ucrt-x86_64\bin\clang++.exe'}
if(!$VulkanHeaders){$VulkanHeaders=Join-Path $taskProject '.private\toolchains\Vulkan-Headers\include'}
if(!(Test-Path -LiteralPath $Compiler)){throw 'Provide a portable LLVM-MinGW C++ compiler using -Compiler'}
if(!(Test-Path -LiteralPath (Join-Path $VulkanHeaders 'vulkan\vulkan.h'))){throw 'Provide Vulkan-Headers 1.4.328 or newer using -VulkanHeaders'}
$taskBuild=Join-Path $taskProject '.private\lsfg-build'
& (Join-Path $CMakeBin 'cmake.exe') -S $PSScriptRoot -B $taskBuild -G Ninja '-DCMAKE_BUILD_TYPE=Release' "-DCMAKE_CXX_COMPILER=$Compiler" "-DCMAKE_C_COMPILER=$($Compiler -replace 'clang\+\+\.exe$','clang.exe')" "-DCMAKE_MAKE_PROGRAM=$(Join-Path $CMakeBin 'ninja.exe')" "-DLSFG_VULKAN_INCLUDE_DIR=$VulkanHeaders"
if($LASTEXITCODE -ne 0){throw 'LSFG CMake configuration failed'}
& (Join-Path $CMakeBin 'cmake.exe') --build $taskBuild -j 6 --target lsfg-host lsfg-pipe
if($LASTEXITCODE -ne 0){throw 'LSFG native compilation failed'}
Copy-Item -LiteralPath (Join-Path $taskBuild 'jub_lsfg_host.dll') -Destination (Join-Path $PSScriptRoot 'playkit\jub_lsfg_host.dll') -Force
Copy-Item -LiteralPath (Join-Path $taskBuild 'jub_lsfg_pipe.exe') -Destination (Join-Path $PSScriptRoot '..\jub_lsfg_pipe.exe') -Force
