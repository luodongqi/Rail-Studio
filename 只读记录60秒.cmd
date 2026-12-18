@echo off
cd /d "%~dp0"
python -m rail_studio.experiment record --seconds 60 --open
pause
