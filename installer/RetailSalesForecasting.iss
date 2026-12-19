; Inno Setup script for Retail Sales Forecasting.
;
; Built by installer\build.ps1, which stages the files in a short folder (%TEMP%\rsf-build\staging by default,
; passed in as StagingDir) because the compiler cannot read paths longer than 260 characters:
;   staging\desktop   self-contained WPF application (dotnet publish)
;   staging\backend   bundled forecasting service (PyInstaller one-folder build)
;   staging\models    GPT-2 weights (backend\scripts\download_gpt2.py)
;
; Manual build:  iscc /DAppVersion=1.1.0 installer\RetailSalesForecasting.iss

#define AppName "Retail Sales Forecasting"
#define AppExe "RetailSalesForecasting.exe"
#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif
#ifndef StagingDir
  #define StagingDir "..\artifacts\staging"
#endif
#ifndef OutputDir
  #define OutputDir "..\artifacts\installer"
#endif

[Setup]
AppId={{8F3B6C2A-4D1E-4B7A-9C55-2E6F1A0B7D93}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
SetupIconFile=..\desktop\src\RetailForecast.Desktop\Assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename=RetailSalesForecasting-Setup-{#AppVersion}
; The bundled service includes PyTorch (torch_cpu.dll alone is ~250 MB). Compress in Inno Setup's separate
; 64-bit LZMA process: inside the 32-bit compiler, large dictionaries run out of address space.
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=2
CloseApplications=yes
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#StagingDir}\desktop\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StagingDir}\backend\*"; DestDir: "{app}\backend"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StagingDir}\models\gpt2\*"; DestDir: "{app}\backend\models\gpt2"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\backend\sql\schema.mysql.sql"; DestDir: "{app}\backend\sql"; Flags: ignoreversion
Source: "..\sample-data\historical_sales_data.csv"; DestDir: "{app}\sample-data"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\backend\.env"

[Code]
var
  DatabasePage: TInputQueryWizardPage;

function EnvFile(): String;
begin
  Result := ExpandConstant('{app}\backend\.env');
end;

procedure InitializeWizard();
begin
  DatabasePage := CreateInputQueryPage(wpSelectTasks,
    'MySQL database',
    'Where should forecasts be stored?',
    'Enter the MySQL 8 server the forecasting service should use. The database is created on first start ' +
    'if the user is allowed to create it. These values can be changed later in Settings.');
  DatabasePage.Add('Host:', False);
  DatabasePage.Add('Port:', False);
  DatabasePage.Add('Database:', False);
  DatabasePage.Add('User:', False);
  DatabasePage.Add('Password:', True);
  DatabasePage.Values[0] := GetPreviousData('DbHost', '127.0.0.1');
  DatabasePage.Values[1] := GetPreviousData('DbPort', '3306');
  DatabasePage.Values[2] := GetPreviousData('DbName', 'retail_forecast');
  DatabasePage.Values[3] := GetPreviousData('DbUser', 'rsf');
  DatabasePage.Values[4] := '';
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DbHost', DatabasePage.Values[0]);
  SetPreviousData(PreviousDataKey, 'DbPort', DatabasePage.Values[1]);
  SetPreviousData(PreviousDataKey, 'DbName', DatabasePage.Values[2]);
  SetPreviousData(PreviousDataKey, 'DbUser', DatabasePage.Values[3]);
end;

{ Upgrades keep the existing service configuration. }
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = DatabasePage.ID) and FileExists(EnvFile());
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Port: Integer;
begin
  Result := True;
  if CurPageID = DatabasePage.ID then
  begin
    Port := StrToIntDef(Trim(DatabasePage.Values[1]), 0);
    if (Trim(DatabasePage.Values[0]) = '') or (Trim(DatabasePage.Values[2]) = '') or (Trim(DatabasePage.Values[3]) = '') then
    begin
      MsgBox('Host, database and user are required.', mbError, MB_OK);
      Result := False;
    end
    else if (Port < 1) or (Port > 65535) then
    begin
      MsgBox('The port must be a number between 1 and 65535.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

{ Percent-encodes everything except RFC 3986 unreserved characters (for the database URL). }
function UrlEncode(const Value: String): String;
var
  I: Integer;
  C: Char;
begin
  Result := '';
  for I := 1 to Length(Value) do
  begin
    C := Value[I];
    if ((C >= 'A') and (C <= 'Z')) or ((C >= 'a') and (C <= 'z')) or ((C >= '0') and (C <= '9'))
      or (C = '-') or (C = '.') or (C = '_') or (C = '~') then
      Result := Result + C
    else
      Result := Result + '%' + Format('%.2x', [Ord(C)]);
  end;
end;

procedure WriteServiceConfig();
var
  Lines: TArrayOfString;
  Credentials: String;
begin
  Credentials := UrlEncode(Trim(DatabasePage.Values[3]));
  if DatabasePage.Values[4] <> '' then
    Credentials := Credentials + ':' + UrlEncode(DatabasePage.Values[4]);

  SetArrayLength(Lines, 5);
  Lines[0] := '# Forecasting service configuration written by the installer.';
  Lines[1] := '# Every RSF_ setting is described in backend/.env.example in the source repository.';
  Lines[2] := 'RSF_DATABASE_URL=mysql+pymysql://' + Credentials + '@' + Trim(DatabasePage.Values[0]) + ':' +
    Trim(DatabasePage.Values[1]) + '/' + UrlEncode(Trim(DatabasePage.Values[2])) + '?charset=utf8mb4';
  Lines[3] := 'RSF_GPT2_MODEL=models/gpt2';
  Lines[4] := 'RSF_LLM_OFFLINE=true';
  { Every value is ASCII after URL encoding, so a plain file without a byte order mark is enough. }
  SaveStringsToFile(EnvFile(), Lines, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not FileExists(EnvFile()) then
    WriteServiceConfig();
end;
