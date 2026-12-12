@echo off
setlocal
set "V2_PROJECT=%~dp0..\examples\V2_J1_J2\project.json"
if not exist "%V2_PROJECT%" goto missing
if exist "%~dp0..\ArmStudio.exe" goto portable
call "%~dp0..\start.cmd" "%V2_PROJECT%" --tool gamepad-panel
exit /b %errorlevel%

:portable
start "" "%~dp0..\ArmStudio.exe" "%V2_PROJECT%" --tool gamepad-panel
exit /b %errorlevel%

:missing
chcp 65001 >nul
echo 缺少 V2 工程，请将此入口保留在 ArmStudio 的 tools 目录，并确认存在：
echo "%V2_PROJECT%"
pause
exit /b 1
