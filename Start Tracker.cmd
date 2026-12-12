@echo off
cd /d "%~dp0"
python -m estate_tracker %*
if errorlevel 1 pause
