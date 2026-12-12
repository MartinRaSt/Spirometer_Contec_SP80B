@echo off
rem Commit all changes and push to GitHub in one step.
rem Usage: git_commit_push.bat "commit message"
cd /d "%~dp0"
call "%~dp0git_commit.bat" %1
if errorlevel 1 exit /b 1
call "%~dp0git_push.bat"
