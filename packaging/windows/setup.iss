; Native, per-user Windows installer. Runtime and dependencies are already assembled.
[Setup]
AppId=ReflexMesh.Workbench
AppName=ReflexMesh
AppVersion=0.6
AppPublisher=ReflexMesh
DefaultDirName={localappdata}\Programs\ReflexMesh
DefaultGroupName=ReflexMesh
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=ReflexMesh-Setup-{#SourceCommit}-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=ReflexMesh
AppMutex=Local\ReflexMesh.Workbench
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\ReflexMesh"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m reflexmesh.workbench"; WorkingDir: "{app}"
Name: "{autodesktop}\ReflexMesh"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m reflexmesh.workbench"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{autoprograms}\Uninstall ReflexMesh"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m reflexmesh.workbench"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,ReflexMesh}"; Flags: nowait postinstall skipifsilent
