; 抖音直播录制器 · 简易版安装包脚本（Inno Setup 6）
; 只支持抖音直播间、录视频（标清/高清）或音频、纯转写；不带语音模型，体积尽量小
; 编译：ISCC.exe build\setup_lite.iss

#define AppName "抖音直播录制器（简易版）"
#define AppVersion "1.1.0"
#define SrcDir "..\dist\瘦身验证\抖音直播录制器简易版"

[Code]
const
  MIN_FREE_MB = 2048;   { 程序约 43MB，首次转写模型约 181MB，留 2GB 余量 }

procedure KillRunningApp();
var
  Rc: Integer;
begin
  Exec(ExpandConstant('{cmd}'),
       '/c taskkill /IM "抖音直播录制器简易版.exe" /F >nul 2>&1',
       '', SW_HIDE, ewWaitUntilTerminated, Rc);
  Sleep(1200);
end;

function DriveCanHost(Root: String): Boolean;
var
  FreeBytes, TotalBytes: Int64;
  Probe: String;
begin
  Result := False;
  if not DirExists(Root) then Exit;
  if not GetSpaceOnDisk64(Root, FreeBytes, TotalBytes) then Exit;
  if (FreeBytes div 1048576) < MIN_FREE_MB then Exit;
  Probe := Root + 'inno_probe.tmp';
  if SaveStringToFile(Probe, 'probe', False) then
  begin
    DeleteFile(Probe);
    Result := True;
  end;
end;

function GetDefaultDir(Param: String): String;
var
  I: Integer;
  Root, Pick: String;
begin
  Pick := '';
  for I := Ord('D') to Ord('Z') do
  begin
    Root := Chr(I) + ':\';
    if DriveCanHost(Root) then
    begin
      Pick := Root;
      Break;
    end;
  end;
  if Pick <> '' then
    Result := Pick + 'Programs\{#AppName}'
  else
    Result := ExpandConstant('{localappdata}\Programs\{#AppName}');
end;

function InitializeSetup(): Boolean;
begin
  KillRunningApp();
  Result := True;
end;

[Setup]
AppId={{C3B9E1D4-6A2F-4B8E-9D71-2F5A8C4E6B19}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=豆包
DefaultDirName={code:GetDefaultDir}
UsePreviousAppDir=no
UsePreviousTasks=no
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\瘦身验证\安装包
OutputBaseFilename=抖音直播录制器_简易版_{#AppVersion}
SetupIconFile=..\bin\recorder.ico
UninstallDisplayIcon={app}\抖音直播录制器简易版.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
AppMutex=Local\DouyinLiveRecorderLite_single_instance
CloseApplications=force
RestartApplications=no

[Languages]
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Excludes: "\data\models\*,\data\browser_profile\*,\output\*,\logs\*,\config\*,\bin\icon_src_*.png,\bin\icon_master.png,\bin\放ffmpeg到这里.txt"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SrcDir}\config\*"; DestDir: "{app}\config"; Flags: recursesubdirs createallsubdirs onlyifdoesntexist

[InstallDelete]
; 覆盖升级前清掉旧 PyInstaller 依赖目录和外置二进制，避免 playwright/onnxruntime 等孤儿文件残留；不碰 data、config、logs、output
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\bin"
Type: filesandordirs; Name: "{app}\ms-playwright"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\抖音直播录制器简易版.exe"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\抖音直播录制器简易版.exe"; Tasks: desktopicon

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\output"
Type: filesandordirs; Name: "{app}\config"
Type: dirifempty; Name: "{app}"

[Run]
Filename: "{app}\抖音直播录制器简易版.exe"; Description: "立即启动 {#AppName}"; Flags: nowait postinstall skipifsilent
