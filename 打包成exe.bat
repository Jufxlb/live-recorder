@echo off
chcp 65001 >nul
cd /d %~dp0
echo ==========================================
echo   播记直播录制器 · 一键重打包（exe + 安装包）
echo ==========================================

set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

echo [1/5] 检查 PyInstaller…
"%PY%" -m pip install -i https://repo.huaweicloud.com/repository/pypi/simple pyinstaller || goto :err

echo [2/5] 打包 exe（标准版 + 简易版）…
"%PY%" -m PyInstaller build\recorder.spec --noconfirm --clean --distpath dist --workpath build\work || goto :err
"%PY%" -m PyInstaller build\recorder_lite.spec --noconfirm --clean --distpath "dist\瘦身验证" --workpath build\work_lite || goto :err

echo [3/5] 拷配置 / ffmpeg / 模型 / 说明…
set APP=dist\播记直播录制器
xcopy config "%APP%\config" /E /I /Y >nul
xcopy bin "%APP%\bin" /E /I /Y >nul
if exist "data\models\small-int8" (
  if not exist "%APP%\data\models\small-int8" xcopy "data\models\small-int8" "%APP%\data\models\small-int8" /E /I /Y >nul
)
copy 使用说明.txt "%APP%\" >nul 2>nul
copy README.md "%APP%\" >nul 2>nul
copy 更新记录.md "%APP%\" >nul 2>nul

rem 简易版：拷配置/ffmpeg/说明，不带语音模型（首次转写自动下载），体积尽量小
set APP2=dist\瘦身验证\播记直播录制器简易版
xcopy config "%APP2%\config" /E /I /Y >nul
if exist "%APP2%\config\anchors.yaml" del "%APP2%\config\anchors.yaml"
"%PY%" -c "import yaml,pathlib; from gui.lite_manager import DEFAULT_CONFIG; pathlib.Path(r'%APP2%\config\anchors.yaml').write_text(yaml.safe_dump(DEFAULT_CONFIG, allow_unicode=True, sort_keys=False), encoding='utf-8')"
rem 简易版只带运行必需：精简 ffmpeg、托盘图标、whisper.cpp 单文件引擎
xcopy bin\ffmpeg.exe "%APP2%\bin\" /I /Y >nul
xcopy bin\ffmpeg-LICENSE.txt "%APP2%\bin\" /I /Y >nul
xcopy bin\recorder.ico "%APP2%\bin\" /I /Y >nul
xcopy bin\whisper "%APP2%\bin\whisper\" /E /I /Y >nul
copy 使用说明.txt "%APP2%\" >nul 2>nul
copy README.md "%APP2%\" >nul 2>nul
copy 更新记录.md "%APP2%\" >nul 2>nul

echo [4/5] 编安装包（需要 Inno Setup 6）…
"%PY%" -c "from recorder import APP_VERSION as v; open(r'build\_ver.txt','w',encoding='utf-8').write(v)"
set /p VER=<build\_ver.txt
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if exist "%ISCC%" (
  "%ISCC%" build\setup.iss || goto :err
  if exist build\setup_lite.iss "%ISCC%" build\setup_lite.iss || goto :err
) else (
  echo    [!] 没找到 Inno Setup，跳过安装包，只出绿色版文件夹
)

"%PY%" scripts\size_report.py --app-dir "%APP2%" --installer "dist\瘦身验证\安装包\播记直播录制器_简易版_%VER%.exe" --out "dist\瘦身验证\size_report.json" || goto :err
"%PY%" scripts\check_size.py --app-dir "%APP2%" --installer "dist\瘦身验证\安装包\播记直播录制器_简易版_%VER%.exe" || goto :err

echo [5/5] 完成
echo   标准版：%APP%\播记直播录制器.exe
echo   简易版：%APP2%\播记直播录制器简易版.exe
echo   安装包：安装包\播记直播录制器_标准版_%VER%.exe / 播记直播录制器_简易版_%VER%.exe
pause
exit /b 0

:err
echo.
echo [!] 出错了，看上面输出。
pause
exit /b 1
