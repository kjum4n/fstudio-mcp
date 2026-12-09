$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw '.NET Framework C# compiler was not found.' }
$source = Join-Path $PSScriptRoot 'native/HmiDtoCheck.cs'
$output = Join-Path $PSScriptRoot 'native/HmiDtoCheck.exe'
& $compiler /nologo /r:System.Xml.Linq.dll /r:System.Runtime.Serialization.dll "/out:$output" $source
if ($LASTEXITCODE -ne 0) { throw 'Native DTO helper build failed.' }
Write-Output $output
