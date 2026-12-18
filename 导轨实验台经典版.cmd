@echo off
cd /d "%~dp0"
python console_rail.py
if errorlevel 1 pause
