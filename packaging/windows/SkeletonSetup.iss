#ifndef AppVersion
  #define AppVersion "16.0.0"
#endif
#ifndef VersionInfoVersion
  #define VersionInfoVersion "16.0.0.0"
#endif
#ifndef PayloadDir
  #error PayloadDir must point to the staged application payload
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist\windows"
#endif

#define AppName "Skeleton"
#define AppPublisher "Apeloff1"
#define AppExeName "Skeleton.exe"
#define AppId "{{CEFEA0CB-7D8A-4D95-B068-FAF2460D76D6}"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#VersionInfoVersion}
DefaultDirName={autopf}\Skeleton
DefaultGroupName=Skeleton
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
UsePreviousPrivileges=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename=Skeleton-Setup-{#AppVersion}-windows-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
Uninstallable=yes
UninstallDisplayName=Skeleton
UninstallDisplayIcon={app}\{#AppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Skeleton"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{group}\Skeleton Local AI (offline)"; Filename: "{app}\{#AppExeName}"; Parameters: "--local-ai"; WorkingDir: "{app}"
Name: "{group}\Skeleton Game Builder"; Filename: "{app}\SkeletonOffline.exe"; Parameters: "creator"; WorkingDir: "{app}"; IconFilename: "{app}\{#AppExeName}"
Name: "{group}\Skeleton Offline CLI"; Filename: "{app}\SkeletonOffline.exe"; WorkingDir: "{app}"
Name: "{group}\Jeeves training modules"; Filename: "{app}\{#AppExeName}"; Parameters: "--studio-tool modules"; WorkingDir: "{app}"
Name: "{group}\Jeeves Adaptive Sim"; Filename: "{app}\{#AppExeName}"; Parameters: "--studio-tool adaptive"; WorkingDir: "{app}"
Name: "{group}\Jeeves Boomerang Queue"; Filename: "{app}\{#AppExeName}"; Parameters: "--studio-tool boomerang"; WorkingDir: "{app}"
Name: "{group}\Repair Skeleton"; Filename: "{app}\{#AppExeName}"; Parameters: "--repair"; WorkingDir: "{app}"
Name: "{autodesktop}\Skeleton"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch Skeleton setup and runtime"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent runasoriginaluser; Check: CanRunUserApp

[UninstallRun]
Filename: "{app}\{#AppExeName}"; Parameters: "--stop --quiet"; WorkingDir: "{app}"; RunOnceId: "StopSkeleton"; Flags: runhidden skipifdoesntexist; Check: CanRunUserApp

; User-generated .env intentionally remains after uninstall. Compose "down"
; preserves named database volumes, which retain the old Mongo root account.
; Deleting .env but retaining volumes breaks reinstall and data recovery.
; Erasing installation credentials and Docker volumes requires an explicit
; user-requested data wipe; do not perform it by default.

[Code]
function CanRunUserApp: Boolean;
begin
  { Never run user configuration, Docker or a payload executable from an
    elevated install or uninstall. Each account owns its runtime lifecycle. }
  Result := (not IsAdminInstallMode) and (not IsAdmin);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := IsAdminInstallMode and (PageID = wpSelectDir);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Target: String;
begin
  Result := '';
  if IsAdminInstallMode then
  begin
    Target := ExpandConstant('{commonpf}\Skeleton');
    { /DIR, saved settings and an existing writable tree must never redirect
      an elevated extraction. No user-write permission is granted here. }
    if CompareText(WizardDirValue, Target) <> 0 then
      Result := 'All-users setup requires the default Program Files folder.'
    else if DirExists(Target) or FileExists(Target) then
      Result := 'An existing Skeleton folder blocks installation. Stop each user runtime and uninstall the previous machine package first. Preserve the private user profiles.';
  end;
end;
