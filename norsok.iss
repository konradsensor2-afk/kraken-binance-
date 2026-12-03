; Skrypt instalatora NORSOK (Inno Setup 6)
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "NORSOK"
#define MyAppExe "NORSOK.exe"

[Setup]
AppId={{8E7B2C4A-5D1F-4A8B-9C3E-2F6D7A1B4C90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=NORSOK
DefaultDirName={autopf}\NORSOK
DefaultGroupName=NORSOK
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=Output
OutputBaseFilename=NORSOK_Setup_{#MyAppVersion}
SetupIconFile=..\norsok.ico
UninstallDisplayIcon={app}\{#MyAppExe}
UninstallDisplayName={#MyAppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\NORSOK\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\INSTRUKCJA_PL.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\NORSOK"; Filename: "{app}\{#MyAppExe}"
Name: "{autoprograms}\NORSOK - instrukcja"; Filename: "{app}\INSTRUKCJA_PL.txt"
Name: "{autodesktop}\NORSOK"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "{cm:LaunchProgram,NORSOK}"; Flags: nowait postinstall skipifsilent
