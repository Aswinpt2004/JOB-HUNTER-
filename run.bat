@echo off
REM JobPilot v3 - double-click to open the dashboard at http://127.0.0.1:8000
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" (
    echo [JobPilot] Creating virtual environment...
    python -m venv venv || (echo Python 3.11+ is required & pause & exit /b 1)
    venv\Scripts\python.exe -m pip install -r requirements.txt
)
venv\Scripts\python.exe -m jobpilot web
pause
