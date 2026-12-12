@echo off
rem Stage all changes and create a commit.
rem Usage: git_commit.bat "commit message"   (without argument the message is asked for)
cd /d "%~dp0"
set "MSG=%~1"
if "%MSG%"=="" set /p MSG=Commit message: 
if "%MSG%"=="" (
    echo ERROR: empty commit message.
    exit /b 1
)
git add -A
git status --short
git commit -m "%MSG%"
if errorlevel 1 exit /b 1
echo Commit done.
