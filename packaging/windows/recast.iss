#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\packaging\out\Recast"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\packaging\dist-win"
#endif
#ifndef IncludeOfflineModels
  #define IncludeOfflineModels "no"
#endif
#ifndef IncludeRuntime
  #define IncludeRuntime "yes"
#endif
#ifndef IsPatch
  #define IsPatch "no"
#endif
#ifndef PatchFromVersion
  #define PatchFromVersion ""
#endif
#ifndef SignedBuild
  #define SignedBuild "no"
#endif

[Setup]
AppId={{B4F43AE6-7FD5-4F59-8CA8-1D91DFF19B7E}
AppName=Recast
AppVersion={#MyAppVersion}
AppPublisher=Recast
DefaultDirName={localappdata}\Programs\Recast
DefaultGroupName=Recast
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#if IncludeRuntime == "yes"
DiskSpanning=yes
DiskSliceSize=1950000000
SlicesPerDisk=1
Compression=lzma2/fast
SolidCompression=no
#else
DiskSpanning=no
Compression=lzma2/max
SolidCompression=yes
#endif
OutputDir={#OutputDir}
OutputBaseFilename=Recast-Setup-v{#MyAppVersion}
UninstallDisplayIcon={app}\Recast.exe
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes
#if SignedBuild == "yes"
SignTool=RecastSign
SignedUninstaller=yes
#endif

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
#if IncludeRuntime == "no"
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "app\models\*,runtime\*,bin\*,app\optional\*"
#elif IncludeOfflineModels == "yes"
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#else
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "app\models\*"
#endif

[Icons]
Name: "{group}\Recast"; Filename: "{app}\Recast.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Recast"; Filename: "{app}\Recast.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[UninstallDelete]
; Saved faces are personal pictures: they go when the app is uninstalled. Upgrades and patches do not run this.
Type: filesandordirs; Name: "{localappdata}\Recast\data\facesets"
; Downloaded update installers are a cache. Nothing needs them after uninstall.
Type: filesandordirs; Name: "{localappdata}\Recast\data\updates"
#if IncludeRuntime == "no"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\bin"
Type: filesandordirs; Name: "{app}\app\optional"
#endif
Type: filesandordirs; Name: "{app}\runtime\python\__pycache__"
Type: filesandordirs; Name: "{app}\server\__pycache__"
Type: filesandordirs; Name: "{app}\app\__pycache__"
Type: filesandordirs; Name: "{app}\app\roop\__pycache__"
Type: filesandordirs; Name: "{app}\app\roop\processors\__pycache__"
Type: filesandordirs; Name: "{app}\app\clip\__pycache__"
Type: filesandordirs; Name: "{app}\app\optional\tensorrt-rtx\cache"
Type: filesandordirs; Name: "{app}\app\models\fast"
Type: files; Name: "{app}\models.path"
Type: files; Name: "{app}\allow-model-downloads.marker"

[Code]
var
#if IsPatch != "yes"
  ModelDirPage: TInputDirWizardPage;
  ModelPacksPage: TInputOptionWizardPage;
#endif
#if IsPatch == "yes"
  PatchInstallDir: String;
  PatchNeedsElevation: Boolean;
#endif

#if IsPatch == "yes"
function InitializeSetup(): Boolean;
var
  ExistingVersion, ExistingInstallDir, RelaunchParams: String;
  RegistryPath: String;
  FoundInstall: Boolean;
  ErrorCode: Integer;
begin
  Result := False;
  RegistryPath := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{B4F43AE6-7FD5-4F59-8CA8-1D91DFF19B7E}_is1';
  FoundInstall := False;
  PatchNeedsElevation := False;
  if RegQueryStringValue(HKCU, RegistryPath, 'DisplayVersion', ExistingVersion) and
     (ExistingVersion = '{#PatchFromVersion}') then begin
    FoundInstall := RegQueryStringValue(HKCU, RegistryPath, 'InstallLocation', ExistingInstallDir);
  end else if RegQueryStringValue(HKLM, RegistryPath, 'DisplayVersion', ExistingVersion) and
              (ExistingVersion = '{#PatchFromVersion}') then begin
    FoundInstall := RegQueryStringValue(HKLM, RegistryPath, 'InstallLocation', ExistingInstallDir);
    PatchNeedsElevation := True;
  end;
  if not FoundInstall then begin
    MsgBox('This patch only applies to Recast {#PatchFromVersion}. Download the full installer from GitHub Releases for other versions.', mbError, MB_OK);
    exit;
  end;
  if not FileExists(AddBackslash(ExistingInstallDir) + 'Recast.exe') then begin
    MsgBox('The Recast {#PatchFromVersion} installation folder could not be found. Download the full installer from GitHub Releases.', mbError, MB_OK);
    exit;
  end;
  PatchInstallDir := RemoveBackslashUnlessRoot(ExistingInstallDir);
  if PatchNeedsElevation and not IsAdmin then begin
    RelaunchParams := GetCmdTail;
    if RelaunchParams <> '' then RelaunchParams := RelaunchParams + ' ';
    RelaunchParams := RelaunchParams + '/PATCHELEVATED=1';
    if not ShellExec('runas', ExpandConstant('{srcexe}'), RelaunchParams, '',
                     SW_SHOWNORMAL, ewNoWait, ErrorCode) then begin
      MsgBox('Windows could not elevate the installer for the machine-wide Recast install.', mbError, MB_OK);
    end;
    exit;
  end;
  Result := True;
end;
#endif

function StartsWithUNC(const Value: String): Boolean;
begin
  Result := (Length(Value) >= 2) and (Copy(Value, 1, 2) = '\\');
end;

function IsAbsoluteModelPath(const Value: String): Boolean;
begin
  Result := ((Length(Value) >= 3) and (Copy(Value, 2, 2) = ':\')) or StartsWithUNC(Value);
end;

function DirectoryContainsFiles(const Directory: String): Boolean;
var
  FindRec: TFindRec;
  ChildPath: String;
begin
  Result := False;
  if not FindFirst(AddBackslash(Directory) + '*', FindRec) then
    exit;
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then begin
        ChildPath := AddBackslash(Directory) + FindRec.Name;
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then begin
          if DirectoryContainsFiles(ChildPath) then begin
            Result := True;
            exit;
          end;
        end else begin
          Result := True;
          exit;
        end;
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

// models.path is UTF-8, with or without a byte order mark. LoadStringsFromFile would read
// a file without one in the ANSI code page and spoil folder names with other letters.
function ReadModelPathFile(const FileName: String): String;
var
  Raw: AnsiString;
  LineEnd: Integer;
begin
  Result := '';
  if not FileExists(FileName) or not LoadStringFromFile(FileName, Raw) then
    exit;
  if (Length(Raw) >= 3) and (Ord(Raw[1]) = $EF) and (Ord(Raw[2]) = $BB) and (Ord(Raw[3]) = $BF) then
    Delete(Raw, 1, 3);
  Result := Utf8Decode(Raw);
  LineEnd := Pos(#10, Result);
  if LineEnd > 0 then
    Result := Copy(Result, 1, LineEnd - 1);
  Result := Trim(Result);
end;

function DefaultModelDir: String;
var
  AppDir, ConfigValue: String;
begin
  ConfigValue := ReadModelPathFile(ExpandConstant('{localappdata}\Recast\data\models.path'));
  if IsAbsoluteModelPath(ConfigValue) then begin
    Result := ConfigValue;
    exit;
  end;

  AppDir := Trim(WizardDirValue);
  if AppDir = '' then
    AppDir := ExpandConstant('{localappdata}\Programs\Recast');

  // Compatibility with early standalone builds that kept this preference beside the app.
  ConfigValue := ReadModelPathFile(AddBackslash(AppDir) + 'models.path');
  if IsAbsoluteModelPath(ConfigValue) then begin
    Result := ConfigValue;
    exit;
  end;

  // Keep weights from older releases where they were stored inside the app.
  if DirectoryContainsFiles(AddBackslash(AppDir) + 'app\models') then begin
    Result := AddBackslash(AppDir) + 'app\models';
    exit;
  end;
  Result := ExpandConstant('{localappdata}\Recast\data\models');
end;

function IsBootstrapMode: Boolean;
begin
  Result := ExpandConstant('{param:BOOTSTRAP|0}') = '1';
end;

#if IsPatch != "yes"
function SelectedModelDir: String;
begin
  if IsBootstrapMode then
    Result := Trim(ExpandConstant('{param:MODELDIR|}'))
  else
    Result := Trim(ModelDirPage.Values[0]);
end;
#endif

#if IsPatch != "yes"
function InitializeSetup(): Boolean;
var
  ModelDir: String;
begin
  Result := True;
  if not IsBootstrapMode then
    exit;
  ModelDir := Trim(ExpandConstant('{param:MODELDIR|}'));
  if not IsAbsoluteModelPath(ModelDir) then begin
    MsgBox('Recast Setup did not receive a valid model folder from the online setup.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  if not ForceDirectories(ModelDir) then begin
    MsgBox('Recast Setup cannot create the selected model folder.', mbError, MB_OK);
    Result := False;
  end;
end;
#endif

procedure InitializeWizard;
begin
#if IsPatch == "yes"
  WizardForm.DirEdit.Text := PatchInstallDir;
  WizardForm.DirEdit.Enabled := False;
  WizardForm.DirBrowseButton.Enabled := False;
#else
  ModelDirPage := CreateInputDirPage(wpSelectDir,
    'Model storage', 'Choose where Recast keeps its AI model files.',
    'This location is saved for your Windows account and kept when Recast is upgraded. Changing it during an upgrade does not move existing model files. Choose a folder outside the program folder to keep weights after uninstalling.',
    False, SetupMessage(msgNewFolderName));
  ModelDirPage.Add('Model files folder:');
  ModelDirPage.Values[0] := DefaultModelDir;

  ModelPacksPage := CreateInputOptionPage(ModelDirPage.ID,
    'Model packs', 'Choose which optional models to download after setup.',
    'The starter models needed for the first swap download on first launch (about 2 GB). Optional packs you skip stay available in Settings > Models.',
    False, False);
  ModelPacksPage.Add('Extra swappers: InSwapper and AlphaFace (about 1.1 GB)');
  ModelPacksPage.Add('Extra enhancers: GFPGAN, CodeFormer, RestoreFormer++ and DMDNet (about 1.6 GB)');
  ModelPacksPage.Add('CLIP masking model (about 350 MB)');
  ModelPacksPage.Values[0] := False;
  ModelPacksPage.Values[1] := False;
  ModelPacksPage.Values[2] := False;
#endif
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
#if IsPatch == "yes"
  Result := False;
#else
  Result := IsBootstrapMode and ((PageID = ModelDirPage.ID) or (PageID = ModelPacksPage.ID));
#endif
end;

function NextButtonClick(CurPageID: Integer): Boolean;
#if IsPatch != "yes"
var
  ModelDir, ProbeFile: String;
#endif
begin
  Result := True;
#if IsPatch != "yes"
  if CurPageID = ModelDirPage.ID then begin
    ModelDir := Trim(ModelDirPage.Values[0]);
    if not IsAbsoluteModelPath(ModelDir) then begin
      MsgBox('Choose a full Windows folder path for model files.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ForceDirectories(ModelDir) then begin
      MsgBox('Recast could not create that model folder. Choose a folder you can write to.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    ProbeFile := AddBackslash(ModelDir) + '.recast-write-check';
    if not SaveStringToFile(ProbeFile, Utf8Encode('Recast'), False) then begin
      MsgBox('Recast cannot write to that folder. Choose another model folder.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    DeleteFile(ProbeFile);
  end;
#endif
end;

procedure CurStepChanged(CurStep: TSetupStep);
#if IsPatch != "yes"
var
  Picks: String;
#endif
begin
  if CurStep = ssPostInstall then begin
#if IsPatch == "yes"
    if not FileExists(ExpandConstant('{app}\allow-model-downloads.marker')) then
      SaveStringToFile(ExpandConstant('{app}\allow-model-downloads.marker'), Utf8Encode('1' + #13#10), False);
#else
    ForceDirectories(ExpandConstant('{localappdata}\Recast\data'));
    SaveStringToFile(ExpandConstant('{localappdata}\Recast\data\models.path'), Utf8Encode(SelectedModelDir + #13#10), False);
    SaveStringToFile(ExpandConstant('{app}\allow-model-downloads.marker'), Utf8Encode('1' + #13#10), False);

    Picks := '';
    if not IsBootstrapMode and ModelPacksPage.Values[0] then
      Picks := Picks + 'swappers/inswapper' + #13#10 + 'swappers/alphaface' + #13#10;
    if not IsBootstrapMode and ModelPacksPage.Values[1] then
      Picks := Picks + 'enhancers/gfpgan' + #13#10 + 'enhancers/codeformer' + #13#10 +
        'enhancers/restoreformer' + #13#10 + 'enhancers/dmdnet' + #13#10;
    if not IsBootstrapMode and ModelPacksPage.Values[2] then
      Picks := Picks + 'masks/clip' + #13#10;
    ForceDirectories(ExpandConstant('{localappdata}\Recast\data'));
    if Picks <> '' then
      SaveStringToFile(ExpandConstant('{localappdata}\Recast\data\initial-model-picks.txt'), Utf8Encode(Picks), False)
    else
      DeleteFile(ExpandConstant('{localappdata}\Recast\data\initial-model-picks.txt'));
#endif
  end;
end;
