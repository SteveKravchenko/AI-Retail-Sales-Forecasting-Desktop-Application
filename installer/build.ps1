<#
.SYNOPSIS
    Builds the Windows installer for Retail Sales Forecasting.

.DESCRIPTION
    1. Runs the desktop unit tests (skip with -SkipTests).
    2. Publishes the WPF application as a self-contained win-x64 folder.
    3. Creates a Python virtual environment, installs the service with CPU-only PyTorch
       and bundles it with PyInstaller (RetailForecastApi.exe).
    4. Starts the bundled service once to prove it runs (SQLite, GPT-2 off).
    5. Downloads the GPT-2 weights so the installed service works offline.
    6. Compiles installer\RetailSalesForecasting.iss with Inno Setup 6.

    Output: artifacts\installer\RetailSalesForecasting-Setup-<version>.exe

    Files are staged in -WorkDir (a short folder under %TEMP% by default) because the installer compiler cannot
    read paths longer than 260 characters, and the bundled Python packages nest deeply.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Version 1.1.0
#>
[CmdletBinding()]
param(
    [string] $Version = '1.1.0',
    [string] $Python = 'python',
    [string] $WorkDir = (Join-Path ([IO.Path]::GetTempPath()) 'rsf-build'),
    [switch] $SkipTests,
    [switch] $SkipInstaller
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$root = Split-Path $PSScriptRoot -Parent
$artifacts = Join-Path $root 'artifacts'
$staging = Join-Path $WorkDir 'staging'
$venv = Join-Path $artifacts 'venv'

function Invoke-Step([string] $Title, [scriptblock] $Action) {
    Write-Host ''
    Write-Host "==> $Title" -ForegroundColor Cyan
    & $Action
}

# Native commands do not stop the script on failure; call this after each one.
function Assert-ExitCode([string] $What) {
    if ($LASTEXITCODE -ne 0) { throw "$What failed with exit code $LASTEXITCODE" }
}

if (Test-Path $staging) { Remove-Item $staging -Recurse -Force }
New-Item -ItemType Directory -Force -Path $staging | Out-Null

if (-not $SkipTests) {
    Invoke-Step 'Desktop unit tests' {
        dotnet test (Join-Path $root 'desktop\tests\RetailForecast.Core.Tests\RetailForecast.Core.Tests.csproj') -c Release
        Assert-ExitCode 'dotnet test'
    }
}

Invoke-Step 'Publish the desktop application' {
    dotnet publish (Join-Path $root 'desktop\src\RetailForecast.Desktop\RetailForecast.Desktop.csproj') `
        -c Release -r win-x64 --self-contained true -p:Version=$Version -o (Join-Path $staging 'desktop')
    Assert-ExitCode 'dotnet publish'
}

Invoke-Step 'Create the Python build environment' {
    if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
        & $Python -m venv $venv
        Assert-ExitCode 'python -m venv'
    }
}
$venvPython = Join-Path $venv 'Scripts\python.exe'

# backend\locks\windows.txt holds the exact versions to bundle, so a new release of a package never reaches the
# installer unannounced. docs\development.md explains how to update it.
Invoke-Step 'Install the forecasting service (locked versions, CPU-only PyTorch)' {
    $backend = Join-Path $root 'backend'
    $lock = Join-Path $backend 'locks\windows.txt'
    & $venvPython -m pip install --upgrade pip
    Assert-ExitCode 'pip upgrade'
    & $venvPython -m pip install torch --no-deps --index-url https://download.pytorch.org/whl/cpu -c $lock
    Assert-ExitCode 'pip install torch'
    & $venvPython -m pip install -r (Join-Path $backend 'requirements.txt') -r (Join-Path $backend 'requirements-llm.txt') `
        -r (Join-Path $backend 'requirements-build.txt') -c $lock
    Assert-ExitCode 'pip install requirements'
}

Invoke-Step 'Bundle the service with PyInstaller' {
    Push-Location (Join-Path $root 'backend')
    try {
        & $venvPython -m PyInstaller packaging\RetailForecastApi.spec --noconfirm --clean `
            --distpath (Join-Path $WorkDir 'pyinstaller\dist') --workpath (Join-Path $WorkDir 'pyinstaller\work')
        Assert-ExitCode 'PyInstaller'
    }
    finally { Pop-Location }
    Copy-Item (Join-Path $WorkDir 'pyinstaller\dist\RetailForecastApi') (Join-Path $staging 'backend') -Recurse
}

Invoke-Step 'Smoke test the bundled service' {
    $exe = Join-Path $staging 'backend\RetailForecastApi.exe'
    $data = Join-Path $WorkDir 'smoke-data'
    $env:RSF_DATABASE_URL = 'sqlite:///' + ($data -replace '\\', '/') + '/smoke.db'
    $env:RSF_LLM_ENABLED = 'false'
    $env:RSF_DATA_DIR = $data
    New-Item -ItemType Directory -Force -Path $data | Out-Null
    $service = Start-Process $exe -ArgumentList '--port', '8799' -PassThru -WindowStyle Hidden
    try {
        $health = $null
        for ($i = 0; $i -lt 60 -and -not $health; $i++) {
            try { $health = Invoke-RestMethod http://127.0.0.1:8799/api/v1/health } catch { Start-Sleep -Seconds 2 }
        }
        if (-not $health) { throw 'The bundled service did not answer the health check.' }
        Write-Host "Bundled service $($health.version) is healthy (forecasting engine: $($health.forecasting_engine))."
    }
    finally {
        Stop-Process -Id $service.Id -Force -ErrorAction SilentlyContinue
        Remove-Item Env:RSF_DATABASE_URL, Env:RSF_LLM_ENABLED, Env:RSF_DATA_DIR -ErrorAction SilentlyContinue
    }
}

Invoke-Step 'Download GPT-2 weights' {
    & $venvPython (Join-Path $root 'backend\scripts\download_gpt2.py') --output (Join-Path $staging 'models\gpt2')
    Assert-ExitCode 'GPT-2 download'
}

if ($SkipInstaller) {
    Write-Host "Staged files are in $staging (installer skipped)."
    return
}

Invoke-Step 'Check staged path lengths' {
    # The installer is compiled from $staging; installed paths are shorter (C:\Program Files\Retail Sales Forecasting).
    $longest = Get-ChildItem $staging -Recurse -File | Sort-Object { $_.FullName.Length } -Descending | Select-Object -First 1
    Write-Host ("Longest staged path: {0} characters" -f $longest.FullName.Length)
    if ($longest.FullName.Length -ge 250) {
        throw "Staged path too long for the installer compiler ($($longest.FullName.Length) characters): $($longest.FullName). Use a shorter -WorkDir."
    }
}

Invoke-Step 'Compile the installer' {
    $iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
    if (-not $iscc) {
        $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
            Where-Object { Test-Path $_ } | Select-Object -First 1
    }
    if (-not $iscc) { throw 'Inno Setup 6 was not found. Install it from https://jrsoftware.org/isdl.php or with: choco install innosetup' }
    & $iscc "/DAppVersion=$Version" "/DStagingDir=$staging" "/DOutputDir=$(Join-Path $artifacts 'installer')" (Join-Path $PSScriptRoot 'RetailSalesForecasting.iss')
    Assert-ExitCode 'Inno Setup'
}

Get-ChildItem (Join-Path $artifacts 'installer') -Filter *.exe | ForEach-Object {
    Write-Host ("Installer: {0} ({1:N0} MB)" -f $_.FullName, ($_.Length / 1MB)) -ForegroundColor Green
}
