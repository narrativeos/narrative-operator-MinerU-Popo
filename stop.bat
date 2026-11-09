@echo off
rem MinerU-Popo for Windows: stop the service that was started from THIS checkout - the API and, through it, the
rem worker it spawned; a worker started on its own (--worker, --all, POPO_API_SPAWN_WORKER=0) is stopped too.
rem Nothing is asked of the machine: no .venv and no packages are needed, only a Python to run popo_setup.py with.
rem A second service running out of a different checkout is not touched - see service_pids in popo_setup.py.
setlocal enabledelayedexpansion
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :start
set PY=
for %%P in (py python python3) do call :probe %%P
if not defined PY (
    echo stop.sh needs any Python to run popo_setup.py with - it imports nothing from the project.
    exit /b 1
)

:start
if defined PY "!PY!" popo_setup.py --stop %*
if defined PY exit /b !ERRORLEVEL!
".venv\Scripts\python.exe" popo_setup.py --stop %*
exit /b %ERRORLEVEL%

rem Any Python will do here: stopping only signals processes.
:probe
if defined PY exit /b
%1 -c "import sys" 1>nul 2>nul && set PY=%1
exit /b
