@echo off
rem MinerU-Popo for Windows: the first run makes the private .venv, installs the packages, fetches the model and
rem starts the API; every later run just starts it - a second service while one is running is refused (stop.bat
rem stops it). What the steps do is in popo_setup.py; run "setup.bat --help" for
rem the options (--port, --host, --model-path, --check, --update, ...). update.bat brings the newest code and then
rem runs this file.
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem A .venv of a run that stopped half-way has a python but no pip: make it again.
if exist ".venv\Scripts\python.exe" if not exist ".venv\Scripts\pip.exe" rmdir /s /q .venv
if exist ".venv\Scripts\python.exe" goto :start

set PY=
for %%P in (py python python3) do call :probe %%P
if not defined PY (
    echo Python 3.10 or newer with venv is needed. Install it from https://www.python.org/downloads/ -
    echo tick "Add python.exe to PATH" - and run setup.bat again.
    exit /b 1
)
echo Making the private environment .venv with !PY! ...
"!PY!" -m venv .venv
if not exist ".venv\Scripts\python.exe" (
    echo could not create .venv
    exit /b 1
)

:start
".venv\Scripts\python.exe" popo_setup.py %*
exit /b %ERRORLEVEL%

rem The first Python that can make a venv with pip in it wins.
:probe
if defined PY exit /b
%1 -c "import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 1>nul 2>nul && set PY=%1
exit /b
