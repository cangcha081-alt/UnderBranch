@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "UB_PY=%~dp0runtime\python"
if not exist "%UB_PY%\python.exe" goto missing
if not exist "%UB_PY%\python314._pth" goto missing
if not exist "%UB_PY%\python314.dll" goto missing
set "PYTHONHOME="
set "PYTHONPATH="
"%UB_PY%\python.exe" -I -B -X utf8 -m underbranch %*
set "UB_RESULT=%ERRORLEVEL%"
if not "%UB_RESULT%"=="0" pause
exit /b %UB_RESULT%

:missing
echo UnderBranch Python runtime is incomplete. Extract the complete package again.
pause
exit /b 1
