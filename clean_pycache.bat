@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Stop the ARM server before running this cleanup.
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%PYTHON%" (
    "%PYTHON%" "%~dp0clean_pycache.py" %*
) else (
    py -3.12 "%~dp0clean_pycache.py" %*
)
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" echo [ERROR] Cleanup failed. Check the messages above.
pause
exit /b %RESULT%
