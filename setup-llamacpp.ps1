# Offline setup for the agreed Windows x64 test build. No downloads or global changes.
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'UniversalAI\runtimes'
$base = Join-Path $root 'llama.cpp'
$manifest = Join-Path $base 'runtime.json'
$platform = 'win-x64-cuda-13.5'
$version = 'b13368'
$folder = Join-Path $base "$version\$platform"
$archives = [ordered]@{
    'llama-b13368-bin-win-cuda-13.5-x64.zip' = '587ec596e095bfdfa796197e47a8cd7116e580bf654d853f46fa5dd6e4efe70e'
    'cudart-llama-bin-win-cuda-13.5-x64.zip' = 'c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba'
}
if ((Test-Path -LiteralPath $manifest) -or (Test-Path -LiteralPath $folder)) {
    throw 'Runtime already present. Existing files will not be overwritten.'
}
foreach ($name in $archives.Keys) {
    $source = Join-Path $root "downloads\$name"
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $archives[$name]) {
        throw "Archive SHA256 mismatch: $name"
    }
}
New-Item -ItemType Directory -Path $folder | Out-Null
foreach ($name in $archives.Keys) {
    Expand-Archive -LiteralPath (Join-Path $root "downloads\$name") -DestinationPath $folder
}
$hashes = @{}
Get-ChildItem -LiteralPath $folder -File |
    Where-Object { $_.Extension -eq '.dll' -or $_.Name -eq 'llama-server.exe' } |
    ForEach-Object { $hashes[$_.Name] = (Get-FileHash -LiteralPath $_.FullName).Hash.ToLowerInvariant() }
if (!$hashes['llama-server.exe'] -or !$hashes['ggml-cuda.dll']) { throw 'Incomplete runtime' }
@{
    version = $version
    platform = $platform
    files = $hashes
    source = 'https://github.com/ggml-org/llama.cpp/releases/tag/b13368'
    archives = @($archives.Values)
} | ConvertTo-Json | Set-Content -LiteralPath $manifest -Encoding utf8
Write-Output "Registered $version in $folder"
