@echo off
cd /d "%~dp0"
echo ===BUILD START %DATE% %TIME%=== > build_log.txt
powershell -NoProfile -ExecutionPolicy Bypass -File "build.ps1" >> build_log.txt 2>&1
echo EXITCODE=%ERRORLEVEL% >> build_log.txt
echo ===BUILD DONE %DATE% %TIME%=== >> build_log.txt
