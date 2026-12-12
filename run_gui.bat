@echo off
rem Start the GUI viewer. Optional argument: folder to open.
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
%PY% spirometer_gui.py %*
