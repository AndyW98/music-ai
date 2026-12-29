@echo off
rem Start the Scoreflow web interface. Extra arguments go to "python -m scoreflow web".
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
    where py >nul 2>&1 && set "PY=py -3"
)
if not defined PY (
    where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo Python 3.12 or later was not found. See docs\getting-started.md.
    pause
    exit /b 1
)

%PY% -c "import sys; raise SystemExit(sys.version_info < (3, 12))" >nul 2>&1
if errorlevel 1 (
    echo Python 3.12 or later is required, but %PY% is older or not working.
    pause
    exit /b 1
)

%PY% -c "import scoreflow.web.server" >nul 2>&1
if errorlevel 1 (
    echo Scoreflow's dependencies are not installed for %PY%.
    echo Create the environment first:
    echo   py -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

%PY% -m scoreflow web %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
    echo.
    echo Scoreflow stopped with error %CODE%.
    pause
)
exit /b %CODE%
