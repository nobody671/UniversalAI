$ErrorActionPreference='Stop'
if ($PWD.Path -ne $PSScriptRoot) { throw 'Run from the project root' }
New-Item -ItemType Directory -Force .tools | Out-Null
$zip='node-v24.24.0-win-x64.zip'
$base='https://nodejs.org/dist/v24.24.0'
$hash=(curl.exe --retry 5 --retry-all-errors -fsS "$base/SHASUMS256.txt" | Select-String "  $zip$").Line.Split(' ')[0]
if($hash -ne '97CDE0E6F2BFC44422CDB37EA507CA06F257B8BD70852EE532D44684E46561FC'){throw 'Unexpected release hash'}
curl.exe --retry 6 --retry-all-errors -fsS "$base/$zip" -o ".tools\$zip"
if((Get-FileHash ".tools\$zip").Hash -ne $hash){throw 'Checksum mismatch'}
tar.exe -xf ".tools\$zip" -C .tools
if ($LASTEXITCODE) { throw 'Extraction failed' }
.\.tools\node-v24.24.0-win-x64\node.exe -v
