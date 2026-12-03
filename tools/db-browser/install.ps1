$ErrorActionPreference = 'Stop'
$version = '3.13.1'
$assetName = "DB.Browser.for.SQLite-v$version-win64.zip"
$destination = Join-Path $PSScriptRoot 'bin'
if (Test-Path -LiteralPath $destination) { throw 'bin 目录已存在，请先核对现有便携版。' }
$asset = @{ browser_download_url="https://github.com/sqlitebrowser/sqlitebrowser/releases/download/v$version/$assetName"; digest=$null }
try {
    $release = Invoke-RestMethod "https://api.github.com/repos/sqlitebrowser/sqlitebrowser/releases/tags/v$version"
    $published = $release.assets | Where-Object name -eq $assetName
    if ($published) { $asset = $published }
} catch { Write-Warning '官方 API 暂不可用，使用官网列出的固定版本下载链接；记录本地 SHA256。' }
$archive = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString() + '.zip')
Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $archive
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
if ($asset.digest -and $asset.digest -ne "sha256:$hash") { throw '下载包 SHA256 与官方发布记录不一致' }
Expand-Archive -LiteralPath $archive -DestinationPath $destination
@{ version=$version; url=$asset.browser_download_url; sha256=$hash; upstream_digest=$asset.digest } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'installed.json') -Encoding utf8
Get-ChildItem -LiteralPath $destination -Recurse -Filter '*.exe' | Select-Object -ExpandProperty FullName
