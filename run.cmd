@echo off
setlocal
set "BUNDLED_PY=%~dp0runtime\python\python.exe"
if exist "%BUNDLED_PY%" (
    "%BUNDLED_PY%" "%~dp0tool\launcher.py" %*
) else (
    where python >nul 2>nul || (echo Python 3.10+ not found. Please run CS2磁轴急停测算.exe or use the portable package. & pause & exit /b 1)
    python "%~dp0tool\launcher.py" %*
)
set "rc=%errorlevel%"
if "%~1"=="" if not "%rc%"=="0" pause
exit /b %rc%
