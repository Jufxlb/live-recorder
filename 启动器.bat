@echo off
cd /d "%~dp0"
set "PORT=8899"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try{$c=New-Object Net.Sockets.TcpClient;$c.Connect('127.0.0.1',%PORT%);$c.Close();exit 0}catch{exit 1}"
if errorlevel 1 (
  start "" ".venv\Scripts\pythonw.exe" "app.py" --lan
  ping -n 5 127.0.0.1 >nul
)
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if exist "%CHROME%" (
  start "" "%CHROME%" --app=http://127.0.0.1:%PORT%/
) else (
  start "" http://127.0.0.1:%PORT%/
)
exit
