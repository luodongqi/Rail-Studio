@echo off
setlocal
cd /d "%~dp0"
set "RAIL_ENV=%USERPROFILE%\anaconda3\envs\rail"
python -c "import tkinter; from PySide6 import QtWidgets,QtSvg" >nul 2>&1
if not errorlevel 1 goto studio
if not exist "%RAIL_ENV%\python.exe" goto classic
setlocal
set "PATH=%RAIL_ENV%;%RAIL_ENV%\Library\bin;%RAIL_ENV%\Scripts;%PATH%"
python -c "import tkinter; from PySide6 import QtWidgets,QtSvg" >nul 2>&1
if not errorlevel 1 goto studio
endlocal
goto classic
:studio
python rail_ui.py
if errorlevel 1 pause
exit /b
:classic
python console_rail.py
if errorlevel 1 pause
