#ifndef MyAppVersion
  #define MyAppVersion "0.4.4"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\packaging\out\Recast"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\packaging\dist-win"
#endif

[Setup]
AppId={{B4F43AE6-7FD5-4F59-8CA8-1D91DFF19B7E}
AppName=Recast
AppVersion={#MyAppVersion}
AppPublisher=Recast
DefaultDirName={localappdata}\Programs\Recast
DefaultGroupName=Recast
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DiskSpanning=yes
DiskSliceSize=1950000000
SlicesPerDisk=1
Compression=lzma2/fast
SolidCompression=no
OutputDir={#OutputDir}
OutputBaseFilename=Recast-Setup-v{#MyAppVersion}
UninstallDisplayIcon={app}\Recast.exe
WizardStyle=modern
CloseApplications=no
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "app\models\*.onnx,app\models\*.pth,app\models\*.pt,app\models\fast\*"
Source: "{#SourceDir}\app\models\*.onnx"; DestDir: "{app}\app\models"; Flags: ignoreversion nocompression recursesubdirs createallsubdirs
Source: "{#SourceDir}\app\models\*.pth"; DestDir: "{app}\app\models"; Flags: ignoreversion nocompression recursesubdirs createallsubdirs
Source: "{#SourceDir}\app\models\*.pt"; DestDir: "{app}\app\models"; Flags: ignoreversion nocompression recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Recast"; Filename: "{app}\Recast.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Recast"; Filename: "{app}\Recast.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime\python\__pycache__"
Type: filesandordirs; Name: "{app}\app\optional\tensorrt-rtx\cache"
Type: filesandordirs; Name: "{app}\app\models\fast"
