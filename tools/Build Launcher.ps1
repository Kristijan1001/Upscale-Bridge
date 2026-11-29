[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$bridgeRoot = Split-Path -Parent $PSScriptRoot
$bridgeCompiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$bridgeOutput = Join-Path $bridgeRoot 'Upscale Bridge.exe'
& $bridgeCompiler /nologo /target:winexe /platform:x64 /optimize+ "/out:$bridgeOutput" "/win32icon:$bridgeRoot\assets\upscale-bridge.ico" "$PSScriptRoot\WindowsLauncher.cs"
if ($LASTEXITCODE -ne 0) { throw 'The Windows launcher build failed.' }
Get-Item -LiteralPath $bridgeOutput | Select-Object FullName, Length
