@echo off
chcp 65001 >nul
cd /d %~dp0
where ffmpeg >nul 2>nul || echo [!] 没检测到 ffmpeg，请把 ffmpeg.exe 放进 bin 文件夹或加到 PATH
python app.py
pause
