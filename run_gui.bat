@echo off
rem Start the GUI. Optional: --db path\to\database.db (default spirometer.db here).
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
%PY% spirometer_gui.py %*
