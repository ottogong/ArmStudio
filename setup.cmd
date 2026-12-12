@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
if defined ARMSTUDIO_PYTHON goto custom
set "BUNDLED_ARM_PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if not exist "%BUNDLED_ARM_PY%" goto system
"%BUNDLED_ARM_PY%" -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))"
if errorlevel 1 goto system
set "ARMSTUDIO_PYTHON=%BUNDLED_ARM_PY%"
:custom
"%ARMSTUDIO_PYTHON%" -m venv .venv
if errorlevel 1 goto failed
goto install
:system
py -3.12 -m venv .venv
if errorlevel 1 goto failed
:install
".venv\Scripts\python.exe" -c "import sys,struct; assert sys.version_info[:2]==(3,12) and struct.calcsize('P')==8, 'ArmStudio needs CPython 3.12 x64'"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --only-binary=:all: -r requirements-win.lock
exit /b %errorlevel%
:failed
echo Install 64-bit Python 3.12 or set ARMSTUDIO_PYTHON to its full executable path.
exit /b 1
