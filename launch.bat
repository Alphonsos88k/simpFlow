@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    set "PYCMD=python"
) else (
    set "PYCMD=py -3"
)
%PYCMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Check that Python 3.10 or newer is installed. https://www.python.org/downloads/
    exit /b 1
)
if "%~1"=="" (
    %PYCMD% studio.py setup --check --auto-mcp
    %PYCMD% studio.py
) else (
    %PYCMD% studio.py %*
)
exit /b %ERRORLEVEL%

