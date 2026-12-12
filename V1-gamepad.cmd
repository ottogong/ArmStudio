@echo off
setlocal
call "%~dp0start.cmd" "%~dp0examples\V1_B125\project.json" --tool gamepad
exit /b %errorlevel%
