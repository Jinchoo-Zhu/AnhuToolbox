; Inno Setup 安装脚本 — Anhu 百宝箱
; 用法:
;   1) 在 PyCharm 里先用 PyInstaller 打包 (AnhuToolbox.spec -> dist\Anhu百宝箱\)
;   2) 用 Inno Setup 6 打开本文件编译, 或命令行执行:
;      "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss
;   3) 产物在 installer\ 目录下
;
; 说明:
;   - 默认安装到 D:\Anhu百宝箱, 无需管理员权限；若安装目录不可写，
;     程序会自动把 data 和自定义库清单放到 %LOCALAPPDATA%\AnhuToolbox。
;   - 若用户在向导里改到受保护目录(如 Program Files), Inno Setup 会自动请求提权。
;   - data\ 里的配置只在首次安装时写入, 升级时不会覆盖用户已有配置;
;     官方 tools 是可选的“安护工具箱”组件, 由安装任务决定是否复制;
;     用户自定义库清单 tools.user.json 始终保留;
;     Npcap 抓包驱动在独立的“可选运行组件”页面选择是否安装。

#define MyAppName "Anhu百宝箱"
#define MyAppVersion "1.2.3"
#define MyAppPublisher "Anhu"
#define MyAppExeName "Anhu百宝箱.exe"

[Setup]
AppId={{7F2B1C3D-4E5A-4B6C-9D8E-1A2B3C4D5E6F}
AppName={#MyAppName}
AppVerName={#MyAppName} {#MyAppVersion}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName=D:\Anhu百宝箱
DefaultGroupName=Anhu百宝箱
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no
OutputDir=installer
OutputBaseFilename=AnhuToolbox_Setup_{#MyAppVersion}
SetupIconFile=anhutoolbox.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UsePreviousTasks=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce
Name: "installtoolbox"; Description: "安装安护工具箱"; GroupDescription: "可选组件"

[Files]
Source: "dist\Anhu百宝箱\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion comparetimestamp
Source: "dist\Anhu百宝箱\lib\*"; DestDir: "{app}\lib"; Flags: ignoreversion comparetimestamp recursesubdirs createallsubdirs
Source: "dist\AnhuUpdater.exe"; DestDir: "{app}"; Flags: ignoreversion comparetimestamp
; tools.json 是工具清单, 每次安装/升级都要用新版本覆盖,
; 否则升级时旧清单不更新, 新增的工具(如 Geek/TCPView)不会出现在工具箱里
Source: "tools\tools.json"; DestDir: "{app}\tools"; Tasks: installtoolbox; Flags: ignoreversion comparetimestamp
; 官方便携工具及资源在升级时同步更新，避免 tools.json 已指向新文件但磁盘上
; 仍是旧版本。用户自己维护的 tools.user.json 单独排除。
Source: "tools\*"; DestDir: "{app}\tools"; Excludes: "tools.json,tools.user.json,toolbox.install-state"; Tasks: installtoolbox; Flags: ignoreversion comparetimestamp recursesubdirs createallsubdirs
Source: "mqtt\broker.zip"; DestDir: "{app}\lib\mqtt"; Flags: ignoreversion comparetimestamp
Source: "mqtt\broker\*"; DestDir: "{app}\lib\mqtt\broker"; Flags: ignoreversion comparetimestamp recursesubdirs createallsubdirs; Check: MqttBrokerSelected

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
var
  OptionalDependenciesPage: TWizardPage;
  NpcapDependencyCheckBox: TNewCheckBox;
  MqttDependencyCheckBox: TNewCheckBox;

procedure RemoveOfficialToolboxFiles();
var
  ToolsDir: String;
begin
  ToolsDir := ExpandConstant('{app}\tools');
  DeleteFile(AddBackslash(ToolsDir) + 'tools.json');
  DeleteFile(AddBackslash(ToolsDir) + 'tools.gresource');
  DeleteFile(AddBackslash(ToolsDir) + 'README.md');
  DelTree(AddBackslash(ToolsDir) + '综合工具', True, True, True);
  DelTree(AddBackslash(ToolsDir) + '硬盘工具', True, True, True);
  DelTree(AddBackslash(ToolsDir) + '读写器工具', True, True, True);
  DelTree(AddBackslash(ToolsDir) + '海康工具', True, True, True);
end;

function IsNpcapInstalled(): Boolean;
begin
  Result :=
    RegKeyExists(HKLM, 'SOFTWARE\Npcap') or
    RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\Npcap') or
    RegKeyExists(HKCU, 'SOFTWARE\Npcap');
end;

procedure InitializeWizard();
begin
  OptionalDependenciesPage := CreateCustomPage(
    wpSelectTasks,
    '可选运行组件',
    '选择需要启用的扩展功能组件；不需要可以跳过，之后仍可从对应功能页补装。');

  NpcapDependencyCheckBox := TNewCheckBox.Create(
    OptionalDependenciesPage);
  with NpcapDependencyCheckBox do
  begin
    Left := 0;
    Top := 0;
    Width := OptionalDependenciesPage.SurfaceWidth;
    Height := ScaleY(17);
    Caption := '安装抓包工具 Npcap';
    Checked := True;
    Parent := OptionalDependenciesPage.Surface;
  end;

  MqttDependencyCheckBox := TNewCheckBox.Create(
    OptionalDependenciesPage);
  with MqttDependencyCheckBox do
  begin
    Left := 0;
    Top := NpcapDependencyCheckBox.Top +
      NpcapDependencyCheckBox.Height + ScaleY(8);
    Width := OptionalDependenciesPage.SurfaceWidth;
    Height := ScaleY(17);
    Caption := '安装 MQTT 服务端';
    Checked := True;
    Parent := OptionalDependenciesPage.Surface;
  end;

end;

function NpcapInstallSelected(): Boolean;
var
  StoredSelection: Cardinal;
begin
  if NpcapDependencyCheckBox <> nil then
    Result := NpcapDependencyCheckBox.Checked
  else
    Result :=
      RegQueryDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallNpcap',
        StoredSelection) and
      (StoredSelection <> 0);
end;

function MqttBrokerSelected(): Boolean;
var
  StoredSelection: Cardinal;
begin
  if MqttDependencyCheckBox <> nil then
    Result := MqttDependencyCheckBox.Checked
  else
    Result :=
      RegQueryDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallMqttBroker',
        StoredSelection) and
      (StoredSelection <> 0);
end;

function InstallNpcapIfNeeded(): Boolean;
var
  Installer: String;
  ResultCode: Integer;
begin
  Result := IsNpcapInstalled();

  // 自动更新必须保持静默；缺少驱动时由抓包页面提示用户安装。
  if not NpcapInstallSelected() then
    exit;

  if WizardSilent() or Result then
    exit;

  Installer := ExpandConstant(
    '{app}\lib\capture\npcap\npcap-1.89.exe');
  if not FileExists(Installer) then
    exit;

  WizardForm.StatusLabel.Caption := '正在等待 Npcap 安装完成...';
  if not ShellExec(
      'runas', Installer, '', '', SW_SHOWNORMAL,
      ewWaitUntilTerminated, ResultCode) then
  begin
    MsgBox(
      'Npcap 安装未能启动。Anhu百宝箱已完成安装，' + #13#10 +
      '可稍后在“抓包分析”页面点击“安装抓包驱动”重试。',
      mbError, MB_OK);
    exit;
  end;

  Result := IsNpcapInstalled();
  if not Result then
    MsgBox(
      '已取消 Npcap 安装。Anhu百宝箱已完成安装，' + #13#10 +
      '可稍后在“抓包分析”页面点击“安装抓包驱动”补装。',
      mbInformation, MB_OK);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  TaskKill: String;
  TaskKillParams: String;
  ResultCode: Integer;
begin
  Result := '';
  NeedsRestart := False;

  // 1.1.7 的旧更新器只传 /CLOSEAPPLICATIONS；百宝箱可能仍有隐藏的
  // 托盘实例占用文件，导致静默安装退出。
  // 静默升级时由安装包自身清理残留实例，不依赖旧更新器的新参数。
  if not WizardSilent() then
    exit;

  TaskKill := ExpandConstant('{sys}\taskkill.exe');
  TaskKillParams :=
    '/F /T /IM "' + ExpandConstant('{#MyAppExeName}') + '"';
  Log('Stopping legacy application processes before silent update.');
  if not Exec(
      TaskKill, TaskKillParams, '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) then
  begin
    Result :=
      '无法清理正在运行的 Anhu百宝箱，系统更新已停止。' +
      '请关闭所有百宝箱窗口后重试。';
    exit;
  end;
  Log(Format('Legacy application cleanup exit code: %d', [ResultCode]));

  // taskkill 在没有匹配进程时返回 128；其他非零值表示清理失败。
  if (ResultCode <> 0) and (ResultCode <> 128) then
    Result :=
      '无法关闭正在运行的 Anhu百宝箱，系统更新已停止。' +
      '请手动退出百宝箱后重试。';
end;

function ApplicationExecutableIsRunning(): Boolean;
var
  ExeName: String;
  Params: String;
  ResultCode: Integer;
  Output: TExecOutput;
  I: Integer;
begin
  // 无法查询时按“可能仍在运行”处理，随后让用户确认并尝试关闭，
  // 避免因权限或安全软件限制而绕过卸载前进程清理。
  Result := True;
  ExeName := ExpandConstant('{#MyAppExeName}');
  Params := '/NH /FO CSV /FI "IMAGENAME eq ' + ExeName + '"';
  try
    if not ExecAndCaptureOutput(
        ExpandConstant('{sys}\tasklist.exe'), Params, '',
        SW_SHOWNORMAL, ewWaitUntilTerminated, ResultCode, Output) then
      exit;
  except
    exit;
  end;
  if ResultCode <> 0 then
    exit;
  Result := False;

  for I := 0 to GetArrayLength(Output.StdOut) - 1 do
    if Pos(ExeName, Output.StdOut[I]) > 0 then
    begin
      Result := True;
      exit;
    end;
end;

function StopApplicationExecutable(): Boolean;
var
  TaskKill: String;
  TaskKillParams: String;
  ResultCode: Integer;
  Attempt: Integer;
begin
  TaskKill := ExpandConstant('{sys}\taskkill.exe');
  TaskKillParams :=
    '/F /T /IM "' + ExpandConstant('{#MyAppExeName}') + '"';
  Log('Stopping application processes before uninstall.');
  if not Exec(
      TaskKill, TaskKillParams, '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) then
  begin
    Result := False;
    exit;
  end;
  Log(Format('Uninstall application cleanup exit code: %d', [ResultCode]));
  Result := (ResultCode = 0) or (ResultCode = 128);
  if not Result then
    exit;

  // 文件句柄释放可能有短暂延迟，确认进程真正退出后再继续删除。
  for Attempt := 1 to 50 do
  begin
    if not ApplicationExecutableIsRunning() then
      exit;
    Sleep(100);
  end;
  Result := False;
end;

function InitializeUninstall(): Boolean;
var
  PromptResult: Integer;
begin
  Result := True;
  if not ApplicationExecutableIsRunning() then
    exit;

  if not UninstallSilent() then
  begin
    PromptResult := MsgBox(
      'Anhu百宝箱正在运行。' + #13#10#13#10 +
      '点击“是”将强制关闭所有百宝箱实例并继续卸载，' +
      '尚未保存的内容可能会丢失。' + #13#10 +
      '点击“否”将取消卸载，请手动退出百宝箱后再试。',
      mbConfirmation, MB_YESNO);
    if PromptResult <> IDYES then
    begin
      Result := False;
      exit;
    end;
  end;

  if not StopApplicationExecutable() then
  begin
    MsgBox(
      '无法关闭正在运行的 Anhu百宝箱，卸载已取消。' + #13#10 +
      '请手动退出所有百宝箱窗口和托盘实例后重试。',
      mbError, MB_OK);
    Result := False;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  StateFile: String;
  NpcapReady: Boolean;
begin
  if CurStep = ssPostInstall then
  begin
    // 旧版曾把 tools 同时打入 lib\tools，这份副本不会被程序使用。
    DelTree(ExpandConstant('{app}\lib\tools'), True, True, True);
    ForceDirectories(ExpandConstant('{app}\tools'));
    StateFile := ExpandConstant('{app}\tools\toolbox.install-state');
    if WizardIsTaskSelected('installtoolbox') then
      SaveStringToFile(StateFile, '1', False)
    else
    begin
      RemoveOfficialToolboxFiles();
      SaveStringToFile(StateFile, '0', False);
    end;

    NpcapReady := InstallNpcapIfNeeded();
    if NpcapInstallSelected() and NpcapReady then
      RegWriteDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallNpcap',
        1)
    else
      RegWriteDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallNpcap',
        0);

    if MqttBrokerSelected() and FileExists(
        ExpandConstant('{app}\lib\mqtt\broker\mosquitto.exe')) then
      RegWriteDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallMqttBroker',
        1)
    else
    begin
      DelTree(
        ExpandConstant('{app}\lib\mqtt\broker'),
        True, True, True);
      RegWriteDWordValue(
        HKCU,
        'Software\AnhuToolbox\InstallOptions',
        'InstallMqttBroker',
        0);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    if MsgBox('是否同时删除用户数据（配置、会话和自定义内容）？' + #13#10 +
              '包括配置、会话、默认工作区、自定义工具清单和日志；' +
              '数据保存在应用 data/log 目录或 %LOCALAPPDATA%\AnhuToolbox 中。' + #13#10#13#10 +
              '点击「是」删除数据，点击「否」保留数据，方便以后重装继续使用。',
              mbConfirmation, MB_YESNO) = IDYES then
    begin
      DelTree(ExpandConstant('{app}\data'), True, True, True);
      DelTree(ExpandConstant('{app}\log'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\AnhuToolbox'), True, True, True);
      DeleteFile(ExpandConstant('{app}\tools\tools.user.json'));
      DeleteFile(ExpandConstant('{app}\tools\toolbox.install-state'));
    end;
  end;
end;
