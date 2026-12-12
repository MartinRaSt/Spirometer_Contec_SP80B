@echo off
rem Download all FVC measurements from the spirometer (USB) into a folder.
rem Usage: run_download.bat [folder]   (default: device_download)
rem Existing records are kept, so it can be run again after new measurements.
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
set "OUT=%~1"
if "%OUT%"=="" set "OUT=device_download"
%PY% spirometer_usb.py --out "%OUT%"
