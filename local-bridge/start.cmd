@echo off
cd /d "%~dp0"
python -I -B bridge.py --minutes 60
if errorlevel 1 pause
