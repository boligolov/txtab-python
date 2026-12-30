# Downloads the vocabularies of the specification to src/txtab/data/. They are not kept in this repository.
# From another address, such as a local copy of the site: scripts/fetch-spec.ps1 http://localhost:8000/spec
param([string]$Url = 'https://texttables.dev/spec')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue' # Windows PowerShell downloads slowly with it
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$root = Split-Path $PSScriptRoot
$dir = Join-Path $root 'src/txtab/data'
$tmp = Join-Path ([IO.Path]::GetTempPath()) ([IO.Path]::GetRandomFileName())
New-Item -ItemType Directory -Force $dir, $tmp | Out-Null
try {
    foreach ($name in 'core', 'extensions', 'ddl') {
        Invoke-WebRequest -UseBasicParsing -Uri "$($Url.TrimEnd('/'))/$name.json" -OutFile (Join-Path $tmp "$name.json")
    }
    Move-Item (Join-Path $tmp '*.json') $dir -Force # only when all of them are here
} finally {
    Remove-Item $tmp -Recurse -Force
}
Write-Output "src/txtab/data: core.json, extensions.json, ddl.json from $Url"
