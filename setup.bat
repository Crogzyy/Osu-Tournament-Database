@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
if not exist .env copy .env.example .env >nul
echo Setup complete. Fill in .env for osu! imports, then run run.bat.
exit /b 0
:failed
echo Setup failed. Check that Python 3.10+ is installed and pip can reach PyPI.
exit /b 1
