@echo off
cd /d "%~dp0"
if exist "%~dp0Upscale Bridge.exe" (
  start "" "%~dp0Upscale Bridge.exe" %*
  exit /b
)
set "BRIDGE_PYTHON=%~dp0python\pythonw.exe"
if not exist "%BRIDGE_PYTHON%" set "BRIDGE_PYTHON=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if exist "%BRIDGE_PYTHON%" (
  start "" "%BRIDGE_PYTHON%" "%~dp0desktop.py" %*
) else (
  python "%~dp0desktop.py" %*
)
