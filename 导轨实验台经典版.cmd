@echo off
cd /d "%~dp0"
python -m rail_studio.console_rail
if errorlevel 1 pause
