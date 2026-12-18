@echo off
cd /d "%~dp0"
python experiment.py record --seconds 60 --open
pause
