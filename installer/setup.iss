; Inno Setup script for TrailCam Sorter
; Requires: Inno Setup 6+ (https://jrsoftware.org/isinfo.php)
; Run after PyInstaller build:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\setup.iss
; Output: installer\output\TrailCamSorter-Setup.exe

#define AppName "TrailCam Sorter"
#define AppVersion "1.4.3"
#define AppPublisher "dagills22191"
#define AppURL "https://github.com/dagills22191/TrailCamAnalyzer"
#define AppExeName "TrailCamSorter.exe"
; GPU build: ISCC /DSourceDir=<gpu dist folder> /FTrailCamSorter-GPU-Setup installer\setup.iss
#ifndef SourceDir
  #define SourceDir "..\dist\TrailCamSorter"
#endif

[Setup]
AppId={{A7E3F2D1-4B8C-4F9A-B2E1-3C7D5F9A1B2E}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
OutputDir=output
OutputBaseFilename=TrailCamSorter-Setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; First-run model download needs ~1 GB free beyond the install itself
ExtraDiskSpaceRequired=1073741824

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[InstallDelete]
; Clear the previous version's bundled libraries first. Installing the CPU build over the
; GPU build otherwise leaves old CUDA DLLs behind and torch fails with WinError 127.
; Only program files live here; settings and models are in the user profile.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
; Launch through Explorer, not directly: Setup runs with RedirectionGuard on and child
; processes inherit it, which blocks the symlinks in the Hugging Face model cache
; (Sort then fails with "[Errno 22] Invalid argument" on info.json).
Filename: "{win}\explorer.exe"; Parameters: """{app}\{#AppExeName}"""; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Remove the downloaded model weights cache on uninstall (optional — comment out to keep)
; Type: filesandordirs; Name: "{usercf}\.cache\kagglehub"
