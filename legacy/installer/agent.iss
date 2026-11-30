; Archived obsolete installer.
#define AppVersion "1.0.0"
[Setup]
AppId={{B7EAA3D4-B70B-4A4A-9C4B-A88193AC2DC9}
AppName=1C Session Control Agent
AppVersion={#AppVersion}
DefaultDirName={autopf}\1C Session Control Agent
PrivilegesRequired=admin
OutputDir=..\..\dist\installers
OutputBaseFilename=1CSessionControlAgentSetup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\..\dist\1CSessionControlClient.exe"; DestDir: "{app}"

[Dirs]
Name: "{commonappdata}\1CSessionControl\Agent\config"
Name: "{commonappdata}\1CSessionControl\Agent\logs"

[Icons]
Name: "{group}\Состояние агента 1С"; Filename: "{app}\1CSessionControlClient.exe"; Parameters: "--tray"
Name: "{group}\Настройка агента 1С"; Filename: "{app}\1CSessionControlClient.exe"; Parameters: "--setup"

[Run]
Filename: "{app}\1CSessionControlClient.exe"; Parameters: "--setup"; Description: "Настроить подключение агента"; Flags: postinstall nowait skipifsilent
