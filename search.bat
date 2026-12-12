@echo off
rem jobbot quick search for Windows: double-click it, or run it from a terminal in this folder.
rem The first run creates a Python environment in .venv and installs jobbot (a few minutes).
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(sys.version_info < (3, 12))" || goto nopython

echo First run: installing jobbot in .venv (a few minutes)...
%PY% -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -e . || goto failed

:run
".venv\Scripts\python.exe" -m jobbot search %*
if not errorlevel 1 if exist "my-search\results.html" start "" "my-search\results.html"
goto end

:nopython
echo jobbot needs Python 3.12 or newer: https://www.python.org/downloads/
echo (On Windows, tick "Add python.exe to PATH" in the installer.)
goto end

:failed
echo The installation failed. Delete the .venv folder and run search.bat again.

:end
echo.
pause
