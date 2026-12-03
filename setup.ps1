# Windows + PowerShell 7. Never replaces existing credentials or user data.
param([switch]$Demo, [switch]$SkipInstall)
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
Push-Location $repo
try {
    $python = Join-Path $repo '.venv-deepagents/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        if ($SkipInstall) { throw 'Python environment missing. Run setup.ps1 without -SkipInstall.' }
        & py -3.11 -m venv .venv-deepagents
        if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.11 (64-bit) and the Windows Python launcher first.' }
    }
    if (-not $SkipInstall) {
        $requirements = if (Test-Path -LiteralPath 'requirements-windows.lock.txt') { 'requirements-windows.lock.txt' } else { 'requirements-deepagents.txt' }
        & $python -m pip install -r $requirements
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the network and Python version.' }
        & $python -m pip check
        if ($LASTEXITCODE -ne 0) { throw 'Dependency validation failed.' }
    }
    if ($Demo) {
        $previousBackend = $env:PET_STORAGE_BACKEND
        try {
            $env:PET_STORAGE_BACKEND = 'sqlite'
            & $python -X utf8 web_main.py --demo
            if ($LASTEXITCODE -ne 0) { throw 'Demo failed.' }
        } finally { $env:PET_STORAGE_BACKEND = $previousBackend }
    } else {
        if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
        & (Join-Path $repo 'tools/mysql/start.ps1')
        if ($LASTEXITCODE -ne 0) { throw 'Database initialization failed.' }
        Write-Host 'Ready. Fill your own model configuration in .env, then run start_companion.cmd.'
    }
} finally { Pop-Location }
