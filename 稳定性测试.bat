@echo off
chcp 65001 >nul
cd /d %~dp0
set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

set MIN=120
if not "%~1"=="" set MIN=%~1

echo ==========================================
echo   长稳监控 · 定时体检运行中的直播录制器
echo   每 30 秒采样一次，共 %MIN% 分钟（按 Ctrl+C 提前结束也会出总结）
echo   录制或盯播进行中跑最有参考价值；报告输出到 dev\soak\
echo ==========================================
"%PY%" soak_test.py --minutes %MIN% --interval 30
echo.
pause