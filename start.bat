@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title 1C Session Control

set "APP_ROLE=%~1"
set "APP_ROLE=%APP_ROLE:"=%"
if not defined APP_ROLE set "APP_ROLE=server-node"

set "PYTHON_CMD="
for %%V in (3.14 3.13 3.12 3.11) do (
  if not defined PYTHON_CMD py -%%V -c "import sys" >nul 2>&1 && set "PYTHON_CMD=py -%%V"
)
if not defined PYTHON_CMD python -c "import sys" >nul 2>&1 && set "PYTHON_CMD=python"
if not defined PYTHON_CMD (
  echo Python 3.11 or newer is required.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating .venv...
  %PYTHON_CMD% -m venv .venv || goto :error
)

".venv\Scripts\python.exe" -c "import fastapi,jinja2,uvicorn,webview" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto :error
)

if /i "%APP_ROLE%"=="control-center" goto :center
if /i "%APP_ROLE%"=="client-agent" goto :agent
if /i "%APP_ROLE%"=="server-node" goto :node
echo Usage: start.bat server-node OR control-center OR client-agent
exit /b 2

:node
".venv\Scripts\python.exe" -m server_node.application
goto :result
:center
".venv\Scripts\python.exe" -m control_center.application
goto :result
:agent
".venv\Scripts\python.exe" -m client_agent.application

:result
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" pause
exit /b %APP_EXIT%

:error
echo Failed to prepare the application.
pause
exit /b 3
