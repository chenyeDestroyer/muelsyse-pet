# Run with PowerShell 7. Reuse credentials on subsequent starts.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$folder = Join-Path $repo '.secrets/mysql'
[void][IO.Directory]::CreateDirectory($folder)
$names = @('root', 'muelsyse', 'sonora')
$present = @($names | Where-Object { Test-Path -LiteralPath (Join-Path $folder $_) })
if ($present.Count -ne $names.Count) {
    $volumes = docker volume ls --format '{{.Name}}'
    if ($LASTEXITCODE -ne 0) { throw 'Could not list Docker volumes.' }
    if ($volumes -contains 'local-projects-mysql_mysql_data') {
        throw 'An initialized volume exists. Restore missing credentials from backup before starting.'
    }
    foreach ($name in $names) {
        if ($present -contains $name) { continue }
        $bytes = [Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
        $secret = [Convert]::ToHexString($bytes).ToLowerInvariant()
        $stream = [IO.File]::Open((Join-Path $folder $name), [IO.FileMode]::CreateNew)
        try {
            $data = [Text.Encoding]::ASCII.GetBytes($secret)
            $stream.Write($data, 0, $data.Length)
        } finally { $stream.Dispose() }
    }
}
docker compose -f (Join-Path $repo 'compose.mysql.yaml') up -d --wait
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$python = Join-Path $repo '.venv-deepagents/Scripts/python.exe'
Push-Location $repo
try {
    $prior = $env:PET_MYSQL_DATABASE
    try {
        foreach ($schema in @('muelsyse_pet', 'muelsyse')) {
            $env:PET_MYSQL_DATABASE = $schema
            & $python -m companion_harness.graph_storage
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    } finally { $env:PET_MYSQL_DATABASE = $prior }
} finally { Pop-Location }
