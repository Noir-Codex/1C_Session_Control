#define AppVersion "1.0.0"
[Setup]
AppId={{7189DE90-CF22-47AB-B663-1D38D2C0982A}
AppName=1C Session Control Center
AppVersion={#AppVersion}
DefaultDirName={autopf}\1C Session Control Center
PrivilegesRequired=admin
OutputDir=..\..\dist\installers
OutputBaseFilename=1CSessionControlCenterSetup
Compression=lzma2
SolidCompression=yes

[Dirs]
Name: "{commonappdata}\1CSessionControl\ControlCenter\config"; Permissions: admins-fullcontrol system-fullcontrol
Name: "{commonappdata}\1CSessionControl\ControlCenter\data"; Permissions: admins-fullcontrol system-fullcontrol
Name: "{commonappdata}\1CSessionControl\ControlCenter\logs"; Permissions: admins-fullcontrol system-fullcontrol

[Files]
Source: "..\..\dist\1CSessionControlCenter.exe"; DestDir: "{app}"
Source: "..\..\control_center\config.example.toml"; DestDir: "{commonappdata}\1CSessionControl\ControlCenter\config"; DestName: "config.toml"; Flags: onlyifdoesntexist
Source: "redist\MicrosoftEdgeWebView2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\1C Session Control Center"; Filename: "{app}\1CSessionControlCenter.exe"
Name: "{commondesktop}\1C Session Control Center"; Filename: "{app}\1CSessionControlCenter.exe"

[Run]
Filename: "{tmp}\MicrosoftEdgeWebView2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Устанавливается компонент WebView2 для окна Control Center..."; Flags: runhidden waituntilterminated
; pywin32 parses options only before the command word: "--startup auto install".
; "update" re-applies the path/start type when upgrading an existing service.
Filename: "{app}\1CSessionControlCenter.exe"; Parameters: "--service --startup auto install"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlCenter.exe"; Parameters: "--service --startup auto update"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "config 1CSessionControlCenter start= auto"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failure 1CSessionControlCenter reset= 86400 actions= restart/60000/restart/60000/restart/60000"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failureflag 1CSessionControlCenter 1"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlCenter.exe"; Parameters: "--service start"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlCenter.exe"; Description: "Открыть Control Center"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\1CSessionControlCenter.exe"; Parameters: "--service stop"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{app}\1CSessionControlCenter.exe"; Parameters: "--service remove"; Flags: runhidden; RunOnceId: "RemoveService"

[Code]
// Stop the running service before files are replaced on upgrade; otherwise the
// locked EXE forces a reboot or leaves the old version running.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop 1CSessionControlCenter', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(3000);
  Result := '';
end;
