; Archived obsolete installer.
#define AppVersion "1.0.0"
[Setup]
AppId={{7189DE90-CF22-47AB-B663-1D38D2C0982A}
AppName=1C Session Control Server
AppVersion={#AppVersion}
DefaultDirName={autopf}\1C Session Control Server
PrivilegesRequired=admin
OutputDir=..\..\dist\installers
OutputBaseFilename=1CSessionControlServerSetup
Compression=lzma2
SolidCompression=yes

[Dirs]
Name: "{commonappdata}\1CSessionControl\Server\config"
Name: "{commonappdata}\1CSessionControl\Server\data"
Name: "{commonappdata}\1CSessionControl\Server\logs"

[Files]
Source: "..\..\dist\1CSessionControlServer.exe"; DestDir: "{app}"
Source: "..\..\config.example.toml"; DestDir: "{commonappdata}\1CSessionControl\Server\config"; DestName: "config.toml"; Flags: onlyifdoesntexist

[Icons]
Name: "{group}\1C Session Control"; Filename: "{app}\1CSessionControlServer.exe"
Name: "{commondesktop}\1C Session Control"; Filename: "{app}\1CSessionControlServer.exe"

[Run]
Filename: "{app}\1CSessionControlServer.exe"; Description: "Открыть панель управления"; Flags: postinstall nowait skipifsilent

