@echo off
rem Run the test suite (uses venv if present).
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set "PY=venv\Scripts\python.exe") else (set "PY=python")
%PY% -m pytest -q tests
