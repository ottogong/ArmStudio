@echo off
setlocal
set "VISION_PROJECT=%~dp0..\examples\vision_table\project.json"
if not exist "%VISION_PROJECT%" goto missing
if exist "%~dp0..\ArmStudio.exe" goto portable
call "%~dp0..\start.cmd" "%VISION_PROJECT%" --tool vision
exit /b %errorlevel%

:portable
start "" "%~dp0..\ArmStudio.exe" "%VISION_PROJECT%" --tool vision
exit /b %errorlevel%

:missing
chcp 65001 >nul
echo 缺少三色桌视觉工程。请将此入口保留在 ArmStudio 的 tools 目录，并确认存在
echo "%VISION_PROJECT%"
pause
exit /b 1
