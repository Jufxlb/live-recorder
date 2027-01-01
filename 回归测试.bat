@echo off
chcp 65001 >nul
cd /d %~dp0
set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python
"%PY%" run_tests.py %*
set RC=%ERRORLEVEL%
if not %RC%==0 (
  echo.
  echo [有未通过的用例，看上面 FAIL / ERROR 那一行]
)
pause
exit /b %RC%