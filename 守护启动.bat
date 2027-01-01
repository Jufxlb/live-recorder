@echo off
chcp 65001 >nul
cd /d %~dp0
echo 守护模式启动：主程序崩溃会自动拉起，日志在 logs\watchdog.log
python guard.py -- app.py --no-browser
pause
