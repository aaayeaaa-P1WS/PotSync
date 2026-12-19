; PotSync 安装包（Inno Setup 6.7+）
; 页面流程：欢迎 → 安装位置 → 安装进度 → 快捷方式复选框 → 完成（含「打开 PotSync」按钮）
; 自动更新与手动安装走同一套完整向导；安装前由 PrepareToInstall 结束现有 PotSync 进程。

#define AppName "PotSync"
#define AppVersion "3.0.1"
#define AppExe "PotSync.exe"
#define Publisher "PotSync"
#define SetupBaseName "PotSync-Setup-" + AppVersion

[Setup]
AppId={{8C1F8F52-6B3E-4B8C-A7F2-42D9735D5FA1}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#Publisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableWelcomePage=no
DisableDirPage=no
OutputDir=..\dist
OutputBaseFilename={#SetupBaseName}
SetupIconFile=..\client\resources\potsync.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
WizardResizable=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
RestartApplications=no
ShowLanguageDialog=auto
VersionInfoVersion=3.0.1.0
VersionInfoProductName={#AppName}
VersionInfoProductVersion=3.0.1
VersionInfoDescription=PotSync 安装程序

[Languages]
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\PotSync.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[UninstallDelete]
Type: files; Name: "{userdesktop}\PotSync.lnk"
Type: files; Name: "{userprograms}\PotSync.lnk"

[Code]
var
  ShortcutPage: TWizardPage;
  ChkDesktop, ChkStartMenu: TNewCheckBox;
  LblShortcutTip: TNewStaticText;
  OpenButton: TNewButton;
  IsUpgrade: Boolean;

function DesktopLink: String;
begin
  Result := ExpandConstant('{userdesktop}\PotSync.lnk');
end;

function StartMenuLink: String;
begin
  Result := ExpandConstant('{userprograms}\PotSync.lnk');
end;

procedure CreateShortcut(const LinkFile: String);
var
  Shell: Variant;
  Shortcut: Variant;
  Target: String;
begin
  Target := ExpandConstant('{app}\{#AppExe}');
  try
    Shell := CreateOleObject('WScript.Shell');
    Shortcut := Shell.CreateShortcut(LinkFile);
    Shortcut.TargetPath := Target;
    Shortcut.WorkingDirectory := ExpandConstant('{app}');
    Shortcut.IconLocation := Target + ',0';
    Shortcut.Description := 'PotSync 一起看 · 多台电脑同步看剧';
    Shortcut.WindowStyle := 1;
    Shortcut.Save;
    Log('已创建快捷方式: ' + LinkFile);
  except
    Log('创建快捷方式失败: ' + LinkFile);
  end;
end;

procedure ApplyShortcuts(DesktopOn, StartOn: Boolean);
begin
  if DesktopOn then
    CreateShortcut(DesktopLink)
  else if FileExists(DesktopLink) then
    DeleteFile(DesktopLink);

  if StartOn then
    CreateShortcut(StartMenuLink)
  else if FileExists(StartMenuLink) then
    DeleteFile(StartMenuLink);
end;

procedure OpenPotSyncClick(Sender: TObject);
var
  ErrorCode: Integer;
begin
  ShellExec('open', ExpandConstant('{app}\{#AppExe}'), '',
    ExpandConstant('{app}'), SW_SHOWNORMAL, ewNoWait, ErrorCode);
  { 模拟点击「完成」按钮，走 Inno 自己的收尾流程 }
  PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);
end;

procedure InitializeWizard;
begin
  ShortcutPage := CreateCustomPage(wpInstalling, '选择快捷方式',
    '选择是否创建 PotSync 快捷方式，然后点击“下一步”。');

  ChkDesktop := TNewCheckBox.Create(ShortcutPage);
  ChkDesktop.Parent := ShortcutPage.Surface;
  ChkDesktop.Left := ScaleX(0);
  ChkDesktop.Top := ScaleY(24);
  ChkDesktop.Width := ScaleX(520);
  ChkDesktop.Height := ScaleY(24);
  ChkDesktop.Caption := '创建桌面快捷方式';
  ChkDesktop.Font.Style := [fsBold];

  ChkStartMenu := TNewCheckBox.Create(ShortcutPage);
  ChkStartMenu.Parent := ShortcutPage.Surface;
  ChkStartMenu.Left := ScaleX(0);
  ChkStartMenu.Top := ScaleY(62);
  ChkStartMenu.Width := ScaleX(520);
  ChkStartMenu.Height := ScaleY(24);
  ChkStartMenu.Caption := '创建开始菜单快捷方式';
  ChkStartMenu.Font.Style := [fsBold];

  // app 常量在 InitializeWizard 阶段还没初始化，不能在这里展开。
  // 先默认都勾上；等进入「选择安装位置」再按已有快捷方式的状态回填。
  ChkDesktop.Checked := True;
  ChkStartMenu.Checked := True;

  LblShortcutTip := TNewStaticText.Create(ShortcutPage);
  LblShortcutTip.Parent := ShortcutPage.Surface;
  LblShortcutTip.Left := ScaleX(0);
  LblShortcutTip.Top := ScaleY(108);
  LblShortcutTip.AutoSize := False;
  LblShortcutTip.WordWrap := True;
  LblShortcutTip.Width := ScaleX(520);
  LblShortcutTip.Height := ScaleY(44);
  LblShortcutTip.Caption := '以后也可以在 PotSync 的「设置 → 快捷方式」里随时创建或删除。';

  OpenButton := TNewButton.Create(WizardForm);
  OpenButton.Parent := WizardForm;
  OpenButton.Caption := '打开 PotSync';
  OpenButton.Width := ScaleX(124);
  OpenButton.Height := WizardForm.NextButton.Height;
  OpenButton.Left := WizardForm.NextButton.Left - OpenButton.Width - ScaleX(8);
  OpenButton.Top := WizardForm.NextButton.Top;
  OpenButton.Visible := False;
  OpenButton.OnClick := @OpenPotSyncClick;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = ShortcutPage.ID then
  begin
    // IsUpgrade 是安装开始前（PrepareToInstall）记下的：老用户沿用现有快捷方式的状态。
    if IsUpgrade then
    begin
      ChkDesktop.Checked := FileExists(DesktopLink);
      ChkStartMenu.Checked := FileExists(StartMenuLink);
    end;
  end;

  if CurPageID = wpFinished then
  begin
    OpenButton.Visible := True;
    WizardForm.FinishedHeadingLabel.Caption := 'PotSync 安装完成';
    WizardForm.FinishedLabel.Caption :=
      'PotSync 已安装到您的电脑。' + #13#10 +
      '点击「打开 PotSync」立即启动，或点击「完成」关闭安装程序。';
  end
  else
    OpenButton.Visible := False;

  if CurPageID = wpSelectDir then
    WizardForm.NextButton.Caption := '安装'
  else if CurPageID = wpFinished then
    WizardForm.NextButton.Caption := '完成'
  else
    WizardForm.NextButton.Caption := '下一步';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = ShortcutPage.ID then
    ApplyShortcuts(ChkDesktop.Checked, ChkStartMenu.Checked);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // 普通流程走向导里的快捷方式页；只有手动用 /SILENT 安装时才在装完后按默认勾选处理。
  if (CurStep = ssPostInstall) and WizardSilent then
    ApplyShortcuts(ChkDesktop.Checked, ChkStartMenu.Checked);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  Cmd: String;
begin
  // 必须在安装文件写入之前判断：此时 {app} 已有效，旧版本的主程序还在原位。
  IsUpgrade := FileExists(ExpandConstant('{app}\{#AppExe}'));

  { 安装前结束现有 PotSync 进程（含旧版带版本号的可执行文件名），
    避免自动更新时文件被占用。排除本安装程序自身（名字里带 Setup）。 }
  Cmd := '-NoProfile -ExecutionPolicy Bypass -Command "' +
    'Get-Process -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.ProcessName -match ''^PotSync(-\d[0-9.]*)?$'' } | ' +
    'Stop-Process -Force; Start-Sleep -Milliseconds 300"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Cmd, '',
    SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Log(Format('已结束现有 PotSync 进程（返回码 %d）', [ResultCode]));
  Result := '';
end;
