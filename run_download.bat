@echo off
rem Download all FVC measurements from the spirometer (USB) into the database
rem used by the GUI (spirometer.db). Existing measurements are kept.
rem Usage: run_download.bat [database]
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
set "DB=%~1"
if "%DB%"=="" set "DB=spirometer.db"
%PY% spirometer_usb.py --db "%DB%"
