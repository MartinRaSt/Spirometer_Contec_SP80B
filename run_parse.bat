@echo off
rem Parse one .dt file: CSV export, parameters and plots.
rem Usage: run_parse.bat <file.dt> [--age 40 --height 180 --female --no-plot ...]
cd /d "%~dp0"
rem Script prints unicode box characters; force UTF-8 output on Windows consoles.
set "PYTHONIOENCODING=utf-8"
if "%~1"=="" (
    echo Usage: run_parse.bat ^<file.dt^> [options]
    exit /b 1
)
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
%PY% spirometer_parse.py %*
