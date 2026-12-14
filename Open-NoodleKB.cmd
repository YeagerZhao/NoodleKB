@echo off
setlocal
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" -I -B -m noodlekb.workbench_launch
if errorlevel 1 pause
