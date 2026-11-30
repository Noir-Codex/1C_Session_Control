#define AppVersion "1.0.0"
[Setup]
AppId={{D61F7359-8DBE-45AC-A616-381C36B42D7D}
AppName=1C Session Control Server Node
AppVersion={#AppVersion}
DefaultDirName={autopf}\1C Session Control Server Node
PrivilegesRequired=admin
OutputDir=..\..\dist\installers
OutputBaseFilename=1CSessionControlServerNodeSetup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\..\dist\1CSessionControlServerNode.exe"; DestDir: "{app}"

[Dirs]
; Root holds policy/snapshot/command journal written by the service; ordinary
; users must not be able to plant files there.
Name: "{commonappdata}\1CSessionControl\ServerNode"; Permissions: system-fullcontrol admins-fullcontrol users-readexec
Name: "{commonappdata}\1CSessionControl\ServerNode\config"; Permissions: system-fullcontrol admins-fullcontrol
Name: "{commonappdata}\1CSessionControl\ServerNode\logs"; Permissions: system-fullcontrol admins-fullcontrol

[Icons]
Name: "{group}\1C Session Control Server"; Filename: "{app}\1CSessionControlServerNode.exe"
Name: "{group}\Настройка Server Node"; Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--setup"
Name: "{commondesktop}\1C Session Control Server"; Filename: "{app}\1CSessionControlServerNode.exe"

[Run]
; pywin32 parses options only before the command word: "--startup auto install".
; "update" re-applies the path/start type when upgrading an existing service.
Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--service --startup auto install"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--service --startup auto update"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "config 1CSessionControlServerNode start= auto"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failure 1CSessionControlServerNode reset= 86400 actions= restart/60000/restart/60000/restart/60000"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failureflag 1CSessionControlServerNode 1"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--service start"; Flags: runhidden waituntilterminated

[UninstallRun]
Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--service stop"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{app}\1CSessionControlServerNode.exe"; Parameters: "--service remove"; Flags: runhidden; RunOnceId: "RemoveService"

[Code]
// Stop the running service before files are replaced on upgrade; otherwise the
// locked EXE forces a reboot or leaves the old version running.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop 1CSessionControlServerNode', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(3000);
  Result := '';
end;
