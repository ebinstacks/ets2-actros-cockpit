@echo off
title ETS2 Cockpit Dashboard Server
color 0B
echo ============================================================
echo   Starting ETS2 Cockpit Dashboard Server...
echo ============================================================

where adb >nul 2>&1
if %errorlevel%==0 (
  echo [USB] Forwarding port 18765 to connected Android phone...
  adb reverse tcp:18765 tcp:18765 >nul 2>&1
)

python "%~dp0server\server.py" %*
pause
