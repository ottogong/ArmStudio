@echo off
setlocal
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0launch_paired_movie.ps1" %*
exit /b %errorlevel%
