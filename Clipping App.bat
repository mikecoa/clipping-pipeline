@echo off
rem Double-click to open the clipping app in your browser.
cd /d "%~dp0"
.venv\Scripts\python -m pipeline.app
if errorlevel 1 pause
