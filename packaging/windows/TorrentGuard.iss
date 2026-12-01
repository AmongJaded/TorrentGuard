; Inno Setup script for a standalone Windows build produced by build.ps1.
; Build on Windows only:  ISCC.exe packaging\windows\TorrentGuard.iss
#define MyAppName "TorrentGuard"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "TorrentGuard"
#define MyAppExeName "TorrentGuard.exe"

[Setup]
AppId={{8D0C4F9E-1C9B-4E0F-9E55-6D3A6F1B2C77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=TorrentGuard-{#MyAppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
DisableProgramGroupPage=yes
SetupIconFile=..\..\assets\icon.ico
LicenseFile=..\..\LICENSE

[Files]
Source: "..\..\dist\TorrentGuard\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
