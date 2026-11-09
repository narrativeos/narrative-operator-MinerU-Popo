@echo off
rem Update MinerU-Popo without starting the API: the newest code (git pull, when this folder is a git clone), then
rem what setup.bat does before a start - the packages, the model files and the settings. The documents already
rem processed, the task queue and the model weights are not touched. Start the API later with setup.bat.
setlocal
cd /d "%~dp0"

if not exist .git goto :nofetch
where git 1>nul 2>nul
if errorlevel 1 (
    echo This folder is a git clone, but git is not installed. Install it, or run "git pull" here yourself,
    echo and then run update.bat again.
    exit /b 1
)
echo Getting the newest MinerU-Popo (git pull) ...
git pull --ff-only
if errorlevel 1 (
    echo.
    echo git pull did not succeed ^(the reason is above^): nothing was updated. Files you changed here can
    echo stop it - "git status" lists them. To keep your edits and the new code: git stash, update.bat, git stash pop.
    exit /b 1
)
goto :setup

:nofetch
echo This copy was not made with git, so it cannot fetch new files itself. Download the newest one, unpack it
echo anywhere and run setup.bat in it: it finds models\, outputs\ and data\ where they are. Checking this copy ...

:setup
call setup.bat --update %*
exit /b %ERRORLEVEL%
