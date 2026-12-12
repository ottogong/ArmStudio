# Install the pinned Windows x64 compiler frontend and AVR package, or reuse matching tools.
[CmdletBinding()]
param(
    [ValidateSet('cli','avr','rp2040')][string]$Core = 'avr',
    [string]$PythonExe
)
$ErrorActionPreference = 'Stop'
# Python launched from PowerShell 7 can pass incompatible module paths to Windows PowerShell 5.
$env:PSModulePath = (Join-Path $PSHOME 'Modules') + [IO.Path]::PathSeparator + $env:PSModulePath
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$mutex = New-Object Threading.Mutex($false, 'Local\ArmStudioArduinoSetup')
try {
    $locked = $mutex.WaitOne(0)
} catch [Threading.AbandonedMutexException] {
    $locked = $true
}
if (!$locked) { $mutex.Dispose(); throw 'Another ArmStudio toolchain installation is running.' }
try {
if (!$PythonExe) { $PythonExe=Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe' }
$cliName = 'arduino-cli.exe'
$pinned = '1.6.0'
$zipHash = '2769b9b282ce597db9679d8ec14d726d57004ca4205ef4d7a795bf36b6cdc9d8'
$releaseExeHash = 'dcdb8823469d2590fbc9690d704efeebb458077ee249dbaae10556140be1f4c2'
$base = Join-Path $env:LOCALAPPDATA "ArmStudio\toolchains\arduino-cli-$pinned"
$installed = Join-Path $base $cliName
$candidates = @($env:ARMSTUDIO_ARDUINO_CLI, $installed,
    (Get-Command arduino-cli -ErrorAction SilentlyContinue).Source,
    (Join-Path $env:ProgramFiles 'Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe'))
$cli = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if ($cli) { Write-Output "Reusing existing CLI: $cli (SHA256 $((Get-FileHash -Algorithm SHA256 -LiteralPath $cli).Hash))" }
if (!$cli) {
    $cache = Join-Path $env:TEMP ('armstudio-cli-' + [guid]::NewGuid().ToString('N'))
    New-Item -Path $cache -ItemType Directory | Out-Null
    $zip = Join-Path $cache 'arduino-cli.zip'
    Invoke-WebRequest -UseBasicParsing -Uri "https://downloads.arduino.cc/arduino-cli/arduino-cli_${pinned}_Windows_64bit.zip" -OutFile $zip
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash -ne $zipHash) { throw 'Arduino CLI archive SHA256 mismatch' }
    Expand-Archive -LiteralPath $zip -DestinationPath $cache
    $candidate = Get-ChildItem -LiteralPath $cache -Recurse -Filter $cliName | Select-Object -First 1
    if (!$candidate) { throw 'CLI binary missing from archive' }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $candidate.FullName).Hash -ne $releaseExeHash) { throw 'Arduino CLI executable SHA256 mismatch' }
    New-Item -Path $base -ItemType Directory -Force | Out-Null
    Copy-Item -LiteralPath $candidate.FullName -Destination $installed -Force
    $cli = $installed
}
& $cli version
if ($LASTEXITCODE -ne 0) { throw 'Could not start Arduino CLI' }
if ($Core -eq 'cli') { Write-Output "CLI ready: $cli"; exit 0 }
$dataDirectory = (& $cli config get directories.data | Out-String).Trim().Trim('"')
if (!(Test-Path -LiteralPath (Join-Path $dataDirectory 'package_index.json'))) {
    & $cli core update-index
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialize Arduino package index' }
}
$id = if ($Core -eq 'avr') { 'arduino:avr' } else { 'rp2040:rp2040' }
$cores = (& $cli core list --json | Out-String | ConvertFrom-Json).platforms
$present = $cores | Where-Object { $_.id -eq $id -and $_.installed_version }
if ($present) {
    Write-Output "Keeping installed $id@$($present.installed_version)"
} elseif ($Core -eq 'avr') {
    & $cli core update-index
    if ($LASTEXITCODE -ne 0) { throw 'Arduino package index update failed' }
    & $cli core install arduino:avr@1.8.8
    if ($LASTEXITCODE -ne 0) { throw 'AVR core installation failed' }
} else {
    & $PythonExe -u (Join-Path $PSScriptRoot 'rp2040_assets.py') $cli
    $upstream = 'https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json'
    if ($LASTEXITCODE -ne 0) {
        Write-Output 'GitHub API staging unavailable. Trying the upstream board index via Arduino CLI.'
        & $cli core update-index --additional-urls $upstream
        if ($LASTEXITCODE -ne 0) { throw 'RP2040 index / package download failed' }
    }
    & $cli core install rp2040:rp2040@6.5.0 --additional-urls $upstream
    if ($LASTEXITCODE -ne 0) { throw 'RP2040 core installation failed' }
}
& $cli core list
if ($LASTEXITCODE -ne 0) { throw 'Could not list installed cores' }
Write-Output "Toolchain ready: $cli"
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}

