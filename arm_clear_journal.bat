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
echo Stop ARM before continuing. All working data and pending operations will be cleared.
set "CONFIRM="
set /p "CONFIRM=Type CLEAR-ALL to continue: "
if not "%CONFIRM%"=="CLEAR-ALL" exit /b 1
"%PYTHON%" -u arm_clear_journal.py --full --apply --confirm CLEAR-ALL --discard-pending
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
