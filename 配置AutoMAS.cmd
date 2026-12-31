@echo off
setlocal
cd /d "%~dp0"
"%~dp0python\python.exe" -B "%~dp0tools\automas\setup_mga_automas.py" --apply %*
set "mga_setup_result=%ERRORLEVEL%"
pause
exit /b %mga_setup_result%
