@echo off
rem Double-click to start everything: Docker Desktop, your self-hosted Postiz and the
rem Clipping app (opens in your browser). Close this window to stop the Clipping app.
title Clipping Studio
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_all.ps1"
if errorlevel 1 pause
