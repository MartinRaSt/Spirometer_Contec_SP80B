@echo off
rem Push the current branch to GitHub (origin).
cd /d "%~dp0"
git remote get-url origin >nul 2>&1
if errorlevel 1 git remote add origin https://github.com/MartinRaSt/Spirometer_Contec_SP80B.git
for /f %%b in ('git rev-parse --abbrev-ref HEAD') do set "BRANCH=%%b"
git push -u origin %BRANCH%
if errorlevel 1 (
    echo ERROR: push failed.
    exit /b 1
)
echo Push done.
