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
UninstallDisplayName=ReflexMesh (preview {#SourceCommit})
AppMutex=Local\ReflexMesh.Workbench
SetupMutex=Local\ReflexMesh.Setup
UsePreviousAppDir=no
DisableDirPage=no
AllowRootDirectory=no
AllowUNCPath=no
AllowNetworkDrive=no
DirExistsWarning=no
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\ReflexMesh"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B -m reflexmesh.workbench"; WorkingDir: "{app}"
Name: "{autodesktop}\ReflexMesh"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B -m reflexmesh.workbench"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{autoprograms}\Uninstall ReflexMesh"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B -m reflexmesh.workbench"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,ReflexMesh}"; Flags: nowait postinstall skipifsilent

[CustomMessages]
english.ExistingInstallation=An existing ReflexMesh installation was detected. This preview never updates files in place.%n%n1. Keep the previous verified setup EXE for rollback and back up your data locally (stop the service before copying).%n2. Stop the ReflexMesh service, close Workbench and the operator browser.%n3. Uninstall ReflexMesh in Windows Settings > Apps > Installed apps.%n4. Run this verified installer again. Settings, downloads and the admission ledger remain under your separate local ReflexMesh data folder.%n%nDo not delete the data folder, restore a stale ledger or retry an uncertain task. If old program files overlap the data folder, inspect the backup before uninstalling.
russian.ExistingInstallation=Обнаружена установленная версия ReflexMesh. Эта предварительная версия не обновляется поверх старых файлов.%n%n1. Сохраните прежний проверенный установщик для отката и локальную резервную копию данных (перед копированием остановите сервис).%n2. Остановите сервис ReflexMesh, закройте Workbench и браузер оператора.%n3. Удалите программу через «Параметры Windows > Приложения > Установленные приложения».%n4. Запустите этот проверенный установщик повторно. Настройки, выгрузки и журнал допуска остаются в отдельной локальной папке данных ReflexMesh.%n%nНе удаляйте папку данных, не восстанавливайте устаревший журнал допуска и не повторяйте операцию с неизвестным результатом. Если файлы старой программы пересекаются с папкой данных, проверьте резервную копию перед удалением.
english.UnsafeDirectory=Choose a dedicated local folder on a fixed disk. The installation cannot overlap Windows, shared system folders or the ReflexMesh data folder, use an aliased drive or a linked/ambiguous path.
russian.UnsafeDirectory=Выберите отдельную локальную папку на внутреннем диске. Установка в системные каталоги, папку данных ReflexMesh, через подставной диск, ссылку или неоднозначный путь запрещена.
english.NonemptyDirectory=This destination is not empty. ReflexMesh never merges a new runtime with existing files. Choose a new empty folder or uninstall the previous version first. Do not delete unknown files or your data folder.
russian.NonemptyDirectory=Выбранная папка не пуста. ReflexMesh не объединяет новую среду выполнения с существующими файлами. Выберите новую пустую папку или сначала удалите прежнюю версию. Не удаляйте неизвестные файлы или папку данных.
english.ActiveWorkbench=Close Workbench, stop the ReflexMesh service and close the operator browser before continuing.
russian.ActiveWorkbench=Остановите сервис ReflexMesh, закройте Workbench и браузер оператора перед продолжением.
english.UnsafeUninstall=The program folder or its descendants contain an unsafe path or link, so uninstall has stopped before deletion. Leave your data untouched and inspect the program path.
russian.UnsafeUninstall=Путь программы или вложенные папки содержат небезопасный путь или ссылку. Удаление остановлено до удаления файлов. Не изменяйте данные и проверьте путь программы.

[Code]
const
  UninstallRegistration = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1';
  WorkbenchMutex = 'Local\ReflexMesh.Workbench';
  InvalidAttributes = $FFFFFFFF;
  FileNotFound = 2;
  PathNotFound = 3;
  DriveFixed = 3;

function WinFileAttributes(const Name: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function WinDriveType(const Root: String): LongWord;
  external 'GetDriveTypeW@kernel32.dll stdcall';
function WinDosDevice(const Drive: String; Buffer: String; BufferSize: LongWord): LongWord;
  external 'QueryDosDeviceW@kernel32.dll stdcall';
function WinLongPath(const Name: String; Buffer: String; BufferSize: LongWord): LongWord;
  external 'GetLongPathNameW@kernel32.dll stdcall';

procedure ReportInstallRefusal(const Reason: String);
begin
  Log('ReflexMesh installation refused: ' + Reason);
  if not WizardSilent then
    MsgBox(Reason, mbError, MB_OK);
end;

function ExistingRegistration(): Boolean;
begin
  // Check legacy 32-bit and current 64-bit registrations, and both scopes.
  // Never run an uninstall command found in the registry automatically.
  Result := RegKeyExists(HKCU32, UninstallRegistration) or
    RegKeyExists(HKCU64, UninstallRegistration) or
    RegKeyExists(HKLM32, UninstallRegistration) or
    RegKeyExists(HKLM64, UninstallRegistration);
end;

function InitializeSetup(): Boolean;
begin
  Result := not ExistingRegistration();
  if not Result then
    ReportInstallRefusal(CustomMessage('ExistingInstallation'));
end;

function IsWithin(const Path, Parent: String): Boolean;
var
  Prefix: String;
begin
  Prefix := AddBackslash(Parent);
  Result := (CompareText(Path, Parent) = 0) or
    (CompareText(Copy(Path, 1, Length(Prefix)), Prefix) = 0);
end;

function Overlaps(const Path, Other: String): Boolean;
begin
  Result := IsWithin(Path, Other) or IsWithin(Other, Path);
end;

function NormalComponent(const Name: String): Boolean;
var
  I, Dot: Integer;
  DeviceName: String;
begin
  Result := False;
  if Length(Name) = 0 then Exit;
  if (Name[Length(Name)] = ' ') or (Name[Length(Name)] = '.') then Exit;
  for I := 1 to Length(Name) do
    if (Ord(Name[I]) < 32) or (Pos(Name[I], '<>:"/\|?*') <> 0) then Exit;

  // DOS device names are not filesystem directories, even with an extension.
  DeviceName := Uppercase(Name);
  Dot := Pos('.', DeviceName);
  if Dot > 0 then DeviceName := Copy(DeviceName, 1, Dot - 1);
  DeviceName := Trim(DeviceName);
  if (DeviceName = 'CON') or (DeviceName = 'PRN') or
     (DeviceName = 'AUX') or (DeviceName = 'NUL') or
     (DeviceName = 'CLOCK$') or (DeviceName = 'CONIN$') or
     (DeviceName = 'CONOUT$') then Exit;
  if Length(DeviceName) = 4 then
    if ((Copy(DeviceName, 1, 3) = 'COM') or
        (Copy(DeviceName, 1, 3) = 'LPT')) and
        (Pos(DeviceName[4], '0123456789¹²³') > 0) then Exit;
  Result := True;
end;

function SafePhysicalPath(const Path: String): Boolean;
var
  Drive, Current, Parent, Buffer, VolumePrefix: String;
  Attr, Count: LongWord;
  ErrorCode: LongInt;
begin
  Result := False;
  if Length(Path) < 4 then Exit;
  if (Path[2] <> ':') or (Path[3] <> '\') then Exit;
  if Pos(Uppercase(Path[1]), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ') = 0 then Exit;
  // No UNC/device syntax, SUBST drives, removable disks or network shares.
  Drive := Copy(Path, 1, 2);
  if WinDriveType(Drive + '\') <> DriveFixed then Exit;
  SetLength(Buffer, 1024);
  Count := WinDosDevice(Drive, Buffer, Length(Buffer));
  if (Count = 0) or (Count >= Length(Buffer)) then Exit;
  VolumePrefix := '\Device\HarddiskVolume';
  if CompareText(Copy(Buffer, 1, Length(VolumePrefix)), VolumePrefix) <> 0 then Exit;
  if CompareText(Path, ExpandFileName(Path)) <> 0 then Exit;

  // Walk every ancestor, including existing parents of a not-yet-created
  // directory. Refuse filesystem links and 8.3/other alternate spellings.
  Current := Path;
  while Length(Current) > 3 do begin
    if not NormalComponent(ExtractFileName(Current)) then Exit;
    Attr := WinFileAttributes(Current);
    if Attr = InvalidAttributes then begin
      ErrorCode := DLLGetLastError;
      if (ErrorCode <> FileNotFound) and (ErrorCode <> PathNotFound) then Exit;
    end else begin
      if (Attr and FILE_ATTRIBUTE_REPARSE_POINT <> 0) or
         (Attr and FILE_ATTRIBUTE_DIRECTORY = 0) then Exit;
      SetLength(Buffer, 32768);
      Count := WinLongPath(Current, Buffer, Length(Buffer));
      if (Count = 0) or (Count >= Length(Buffer)) then Exit;
      if CompareText(Copy(Buffer, 1, Count), Current) <> 0 then Exit;
    end;
    Parent := ExtractFileDir(Current);
    if Length(Parent) >= Length(Current) then Exit;
    Current := Parent;
  end;
  // Only a regular local volume root can terminate that walk.
  Result := CompareText(Current, Drive + '\') = 0;
end;

function OverlapsProtected(const Path, Protected: String): Boolean;
var
  Root: String;
begin
  Root := RemoveBackslashUnlessRoot(Protected);
  // If a protected path itself is redirected/aliased or cannot be inspected,
  // there is no reliable lexical separation between it and the destination.
  Result := not SafePhysicalPath(Root);
  if not Result then Result := Overlaps(Path, Root);
end;

function SafeProgramDirectory(const Path: String): Boolean;
var
  LocalData: String;
begin
  Result := False;
  if not SafePhysicalPath(Path) then Exit;
  // The runtime stores operator data independently of {app}. Protect both
  // the known folder and the environment spelling used by the application.
  if OverlapsProtected(Path, ExpandConstant('{localappdata}\ReflexMesh')) or
     OverlapsProtected(Path, ExpandConstant('{localappdata}\ReflexMesh\data')) then Exit;
  LocalData := GetEnv('LOCALAPPDATA');
  if LocalData = '' then Exit;
  if OverlapsProtected(Path, AddBackslash(LocalData) + 'ReflexMesh') or
     OverlapsProtected(Path, AddBackslash(LocalData) + 'ReflexMesh\data') then Exit;
  if OverlapsProtected(Path, ExpandConstant('{win}')) or
     OverlapsProtected(Path, ExpandConstant('{commonpf64}')) or
     OverlapsProtected(Path, ExpandConstant('{commonpf32}')) or
     OverlapsProtected(Path, ExpandConstant('{commonappdata}')) then Exit;
  Result := True;
end;

function FreshDestination(const Path: String): Boolean;
var
  FindRec: TFindRec;
  Attr: LongWord;
  ErrorCode: LongInt;
begin
  Result := False;
  Attr := WinFileAttributes(Path);
  if Attr = InvalidAttributes then begin
    ErrorCode := DLLGetLastError;
    Result := (ErrorCode = FileNotFound) or (ErrorCode = PathNotFound);
    Exit;
  end;
  // Recheck, rather than assuming the earlier path walk is still current.
  if (Attr and FILE_ATTRIBUTE_REPARSE_POINT <> 0) or
     (Attr and FILE_ATTRIBUTE_DIRECTORY = 0) then Exit;
  if not FindFirst(AddBackslash(Path) + '*', FindRec) then Exit;
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then Exit;
    until not FindNext(FindRec);
    Result := True;
  finally
    FindClose(FindRec);
  end;
end;

function InstallationError(const Candidate: String): String;
var
  Path: String;
begin
  if ExistingRegistration() then begin
    Result := CustomMessage('ExistingInstallation');
    Exit;
  end;
  if CheckForMutexes(WorkbenchMutex) then begin
    Result := CustomMessage('ActiveWorkbench');
    Exit;
  end;
  Path := RemoveBackslashUnlessRoot(Candidate);
  if not SafeProgramDirectory(Path) then
    Result := CustomMessage('UnsafeDirectory')
  else if not FreshDestination(Path) then
    Result := CustomMessage('NonemptyDirectory')
  else
    Result := '';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Reason: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    Reason := InstallationError(WizardDirValue);
    Result := Reason = '';
    if not Result then ReportInstallRefusal(Reason);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // The final actual destination, including /DIR in a silent install, must
  // pass regardless of which wizard pages were displayed.
  Result := InstallationError(ExpandConstant('{app}'));
  NeedsRestart := False;
  if Result <> '' then Log('ReflexMesh installation refused: ' + Result);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Reason: String;
begin
  if CurStep = ssInstall then begin
    Reason := InstallationError(ExpandConstant('{app}'));
    if Reason <> '' then begin
      ReportInstallRefusal(Reason);
      Abort;
    end;
  end;
end;

function SafeUninstallTree(const Path: String): Boolean;
var
  FindRec: TFindRec;
  Attr: LongWord;
begin
  Result := False;
  // A junction introduced after installation must not redirect deletion
  // of paths in Inno's uninstall log to operator data or another app.
  Attr := WinFileAttributes(Path);
  if (Attr = InvalidAttributes) or
     (Attr and FILE_ATTRIBUTE_REPARSE_POINT <> 0) or
     (Attr and FILE_ATTRIBUTE_DIRECTORY = 0) then Exit;
  if not FindFirst(AddBackslash(Path) + '*', FindRec) then Exit;
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then begin
        if FindRec.Attributes and FILE_ATTRIBUTE_REPARSE_POINT <> 0 then Exit;
        if FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
          if not SafeUninstallTree(AddBackslash(Path) + FindRec.Name) then Exit;
      end;
    until not FindNext(FindRec);
    Result := True;
  finally
    FindClose(FindRec);
  end;
end;

function UninstallPathIsSafe(): Boolean;
var
  Path: String;
begin
  Path := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  Result := SafeProgramDirectory(Path);
  if Result then Result := SafeUninstallTree(Path);
  if not Result then begin
    Log('ReflexMesh uninstall refused: unsafe installation tree');
    if not UninstallSilent then
      MsgBox(CustomMessage('UnsafeUninstall'), mbError, MB_OK);
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := UninstallPathIsSafe();
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then begin
    if not UninstallPathIsSafe() then Abort;
    if CheckForMutexes(WorkbenchMutex) then begin
      Log('ReflexMesh uninstall refused: Workbench running');
      if not UninstallSilent then
        MsgBox(CustomMessage('ActiveWorkbench'), mbError, MB_OK);
      Abort;
    end;
  end;
end;
