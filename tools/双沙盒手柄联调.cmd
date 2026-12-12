@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
pushd "%~dp0.." || exit /b 1
if exist "runtime\python.exe" goto portable
if not exist ".venv\Scripts\python.exe" goto missing
".venv\Scripts\python.exe" -u "tools\compare_gamepads.py" %*
goto done
:portable
call "python.cmd" -u "tools\compare_gamepads.py" %*
goto done
:missing
echo ArmStudio Python environment unavailable. Run setup.cmd in the development checkout.
pause
popd
exit /b 1
:done
set "result=%errorlevel%"
pause
popd
exit /b %result%
