@echo off
setlocal

REM Start the Abaqus + Fortran Runner Web UI and open it in the default browser.
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python was not found in PATH. Please install Python 3 and try again.
    pause
    exit /b 1
)

echo Starting Abaqus + Fortran Runner Web UI...
python "%~dp0app\web_app.py" %*
if errorlevel 1 (
    echo [ERROR] Web UI exited with an error.
    pause
    exit /b 1
)
