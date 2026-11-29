@echo off
cd /d "%~dp0"
set "BRIDGE_PYTHON=%~dp0python\python.exe"
if not exist "%BRIDGE_PYTHON%" set "BRIDGE_PYTHON=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if exist "%BRIDGE_PYTHON%" (
  "%BRIDGE_PYTHON%" -m pc.service %*
) else (
  python -m pc.service %*
)
if errorlevel 1 pause
