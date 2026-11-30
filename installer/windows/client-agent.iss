#define AppVersion "1.0.0"
[Setup]
AppId={{B7EAA3D4-B70B-4A4A-9C4B-A88193AC2DC9}
AppName=1C Session Control Client Agent
AppVersion={#AppVersion}
DefaultDirName={autopf}\1C Session Control Client Agent
PrivilegesRequired=admin
OutputDir=..\..\dist\installers
OutputBaseFilename=1CSessionControlClientAgentSetup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\..\dist\1CSessionControlClientAgent.exe"; DestDir: "{app}"

[Dirs]
Name: "{commonappdata}\1CSessionControl\Agent"; Permissions: users-readexec
Name: "{commonappdata}\1CSessionControl\Agent\config"; Permissions: system-fullcontrol admins-fullcontrol
Name: "{commonappdata}\1CSessionControl\Agent\logs"; Permissions: users-readexec
Name: "{commonappdata}\1CSessionControl\Agent\ipc"; Permissions: users-modify

[Icons]
Name: "{group}\Состояние Client Agent"; Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--tray"
Name: "{group}\Настройка Client Agent"; Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--setup"

[Registry]
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "1CSessionControlClientAgentTray"; ValueData: """{app}\1CSessionControlClientAgent.exe"" --tray"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--service install --startup auto"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failure 1CSessionControlAgent reset= 86400 actions= restart/5000/restart/15000/restart/30000"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "failureflag 1CSessionControlAgent 1"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--setup"; Description: "Настроить Client Agent"; Flags: postinstall waituntilterminated skipifsilent
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--service start"; Flags: runhidden waituntilterminated
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--tray"; Description: "Показать состояние агента"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--service stop"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{app}\1CSessionControlClientAgent.exe"; Parameters: "--service remove"; Flags: runhidden; RunOnceId: "RemoveService"
