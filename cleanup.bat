@echo off
rem Remove the imported cookies and the local traces.
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.10+ is required and was not found in PATH. 1>&2
    exit /b 1
)
python -m gemini_web.cleanup %*
exit /b %errorlevel%
