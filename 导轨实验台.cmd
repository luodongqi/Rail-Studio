@echo off
cd /d "%~dp0"
python -c "from PySide6 import QtWidgets,QtSvg" >nul 2>&1
if errorlevel 1 (
  python console_rail.py
) else (
  python rail_ui.py
)
if errorlevel 1 pause
