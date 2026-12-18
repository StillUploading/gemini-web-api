@echo off
rem Launch the OpenAI-compatible API on 127.0.0.1:8765.
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.10+ is required and was not found in PATH. 1>&2
    exit /b 1
)
python -m gemini_web.server %*
exit /b %errorlevel%
