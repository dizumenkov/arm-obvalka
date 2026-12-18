@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [ERROR] Virtual environment not found.
    pause
    exit /b 1
)
set PYTHONUTF8=1
if "%~1"=="" (
    "%PYTHON%" -u arm_scale_setup.py --edit --debug
) else (
    "%PYTHON%" -u arm_scale_setup.py %*
)
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
