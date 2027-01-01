; 播记直播录制器 · 标准版安装包脚本（Inno Setup 6）
; 编译：ISCC.exe build\setup.iss

#define AppName "播记直播录制器"
#define AppVersion "1.1.0"
#define SrcDir "..\dist\播记直播录制器"

[Code]
const
  MIN_FREE_MB = 3072;   { 装完整版要 1GB 出头，留 3GB 余量 }

procedure KillRunningApp();
var
  Rc: Integer;
begin
  { 安装前先关掉正在运行的旧实例，避免"请关闭程序"卡住安装 }
  Exec(ExpandConstant('{cmd}'),
       '/c taskkill /IM "播记直播录制器.exe" /F >nul 2>&1',
       '', SW_HIDE, ewWaitUntilTerminated, Rc);
  Sleep(1200);
end;

{ 固定磁盘、空间够、当前用户能写，才算可装 }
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

{ 默认目录：D 到 Z 里第一个能装的盘，都没有才回落到 C 的用户目录 }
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
AppId={{8F1A5B92-3C7D-4E61-9A2F-5D6C1B0E7A34}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=豆包
DefaultDirName={code:GetDefaultDir}
UsePreviousAppDir=no
UsePreviousTasks=no
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\安装包
OutputBaseFilename=播记直播录制器_标准版_{#AppVersion}
SetupIconFile=..\bin\recorder.ico
UninstallDisplayIcon={app}\播记直播录制器.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
AppMutex=Local\DouyinLiveRecorder_single_instance
CloseApplications=force
RestartApplications=no

[Languages]
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Excludes: "data\browser_profile\*,output\*,logs\*,bin\icon_src_*.png,bin\icon_master.png,bin\放ffmpeg到这里.txt"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}（标准版）"; Filename: "{app}\播记直播录制器.exe"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{autodesktop}\{#AppName}（标准版）"; Filename: "{app}\播记直播录制器.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\播记直播录制器.exe"; Description: "立即启动 {#AppName}"; Flags: nowait postinstall skipifsilent



