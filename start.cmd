@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" goto setup
"%~dp0.venv\Scripts\python.exe" "%~dp0tools\check_runtime.py"
if not errorlevel 1 goto ready
:setup
pushd "%~dp0"
call "%~dp0setup.cmd"
set "ARM_SETUP_STATUS=%errorlevel%"
popd
if not "%ARM_SETUP_STATUS%"=="0" goto failed
:ready
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" %*
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
