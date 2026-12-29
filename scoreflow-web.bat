@echo off
rem Set up the Scoreflow environment if needed and start the web interface.
rem Extra arguments go to "python -m scoreflow web".
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" (
    call :check ".venv\Scripts\python.exe"
    if defined PY goto have_env
    echo The environment in .venv uses Python older than 3.12.
    echo Delete the .venv folder and run this again.
    pause
    exit /b 1
)

call :check py -3.12
if not defined PY call :check py -3.13
if not defined PY call :check py -3.14
if not defined PY call :check py -3
if not defined PY call :check python
if not defined PY call :check python3

if not defined PY (
    echo Python 3.12 or later is needed. Install it from https://www.python.org/downloads/ and run this again.
    pause
    exit /b 1
)

echo Creating the environment in .venv ...
%PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" (
    echo The environment could not be created in .venv.
    pause
    exit /b 1
)

:have_env
set "PY=.venv\Scripts\python.exe"

%PY% -c "import scoreflow.web.server" >nul 2>&1
if errorlevel 1 (
    echo Installing the requirements ...
    where uv >nul 2>&1
    if not errorlevel 1 (
        uv pip install --python "%PY%" -r requirements.txt
    ) else (
        %PY% -m pip install -r requirements.txt
    )
    %PY% -c "import scoreflow.web.server" >nul 2>&1
    if errorlevel 1 (
        echo The requirements could not be installed. Check your internet connection and run this again.
        pause
        exit /b 1
    )
)

%PY% -m scoreflow web %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
    echo.
    echo Scoreflow stopped with error %CODE%.
    pause
)
exit /b %CODE%

:check
rem Test whether the command in %* is Python 3.12 or later; set PY if so.
%* -c "import sys; raise SystemExit(sys.version_info < (3, 12))" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0
