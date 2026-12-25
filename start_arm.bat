@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [ERROR] Virtual environment not found: .venv\Scripts\python.exe
    echo Create it first:
    echo   py -3.12 -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

rem Read the same effective configuration as run.py, before setting defaults.
for /f "tokens=1,2" %%A in ('""%PYTHON%" -c "from dotenv import load_dotenv; import os; load_dotenv('.env', override=True); print(os.getenv('ARM_HOST', '127.0.0.1'), int(os.getenv('ARM_PORT', '8000')))""') do (
    set "ARM_HOST=%%A"
    set "ARM_PORT=%%B"
)
if not defined ARM_HOST set "ARM_HOST=127.0.0.1"
if not defined ARM_PORT set "ARM_PORT=8000"
echo Configured listen address: %ARM_HOST%:%ARM_PORT%
set "ARM_URL=http://127.0.0.1:%ARM_PORT%"

rem Display Python warnings and errors live in the dedicated server window.
rem -u avoids buffering; -W default includes RuntimeWarning/DeprecationWarning.
set "PYTHONUNBUFFERED=1"
set "PYTHONWARNINGS=default"

rem Reuse an already running local server, otherwise open a dedicated server window.
powershell -NoProfile -Command "try { $r=Invoke-WebRequest -UseBasicParsing -Uri '%ARM_URL%/api/health' -TimeoutSec 2; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo Starting ARM service on %ARM_URL% ...
    start "ARM Obvalka - server" /D "%CD%" cmd /k ""%PYTHON%" -u -W default run.py"
) else (
    echo ARM service is already running. Restart the server to apply changed host or port settings.
)

rem Wait for the health endpoint before opening the application.
powershell -NoProfile -Command "$url='%ARM_URL%/api/health'; for ($i=0; $i -lt 30; $i++) { try { $r=Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2; if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 400) { exit 0 } } catch {} ; Start-Sleep -Seconds 1 }; exit 1"
if errorlevel 1 (
    echo [ERROR] Service did not respond at %ARM_URL%/api/health
    echo Check the server window for errors.
    pause
    exit /b 1
)

echo Opening %ARM_URL% ...
start "" "%ARM_URL%/"
exit /b 0
