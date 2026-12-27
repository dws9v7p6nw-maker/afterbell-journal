@echo off
rem Double-click to launch. The first run sets up a private Python environment.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto launch

echo Setting up Afterbell Journal for the first time - this takes a minute...
set "PY=python"
for %%V in (310 311 312 313) do if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
"%PY%" -m venv .venv
if errorlevel 1 goto nopython
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto pipfailed

:launch
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:nopython
echo.
echo Python 3.10 or newer is required. Install it from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during setup, then run this again.
pause
exit /b 1

:pipfailed
echo Installing PySide6 failed - see the message above.
rmdir /s /q .venv
pause
exit /b 1
