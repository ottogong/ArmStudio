@echo off
setlocal
if exist "%~dp0..\ArmStudio.exe" goto portable
call "%~dp0..\start.cmd" --tool desk-cv %*
exit /b %errorlevel%

:portable
start "" "%~dp0..\ArmStudio.exe" --tool desk-cv %*
exit /b %errorlevel%
