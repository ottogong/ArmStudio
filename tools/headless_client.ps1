# A Windows PowerShell 5.1+ closed-loop client. No Python import in the client.
[CmdletBinding()]
param([string]$Project = (Join-Path $PSScriptRoot '..\examples\V2_J1_J2'),
      [string]$Python = (Join-Path $PSScriptRoot '..\runtime\python.exe'))

$ErrorActionPreference = 'Stop'
$projectItem = Get-Item -LiteralPath $Project
if ($projectItem.PSIsContainer) {
    $projectItem = Get-Item -LiteralPath (Join-Path $projectItem.FullName 'project.json')
}
$start = New-Object System.Diagnostics.ProcessStartInfo
$start.FileName = (Get-Item -LiteralPath $Python).FullName
$start.Arguments = '-B -X utf8 -m studio.headless_stream "' + $projectItem.FullName + '"'
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardInput = $true
$start.RedirectStandardOutput = $true
$start.WorkingDirectory = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$process = [System.Diagnostics.Process]::Start($start)

function Invoke-ArmStudioStepRequest([hashtable] $Request) {
    $process.StandardInput.WriteLine((ConvertTo-Json -InputObject $Request -Compress -Depth 8))
    $process.StandardInput.Flush()
    $line = $process.StandardOutput.ReadLine()
    if ($null -eq $line) { throw 'Simulation ended before replying.' }
    $packet = ConvertFrom-Json -InputObject $line
    if (-not $packet.ok) { throw $packet.error.message }
    return $packet.result
}

try {
    $info = Invoke-ArmStudioStepRequest @{op='describe'}
    $state = Invoke-ArmStudioStepRequest @{op='observe'}
    $axis = $info.axes[0]
    $here = [double]$state.q_rad.$axis
    $limits = $info.limits_rad.$axis
    $end = if (($limits[1]-$here) -ge ($here-$limits[0])) { $limits[1] } else { $limits[0] }
    $goal = $here + 0.08*($end-$here)
    $target = @{}
    $target[$axis] = $goal
    $null = Invoke-ArmStudioStepRequest @{op='step'; count=0; target_rad=$target}
    for ($batch=0; $batch -lt 100; $batch++) {
        $state = Invoke-ArmStudioStepRequest @{op='step'; count=10}
        if ([Math]::Abs($state.q_rad.$axis-$goal) -lt 0.005) { break }
    }
    [PSCustomObject]@{axis=$axis; target_rad=$goal; feedback_rad=$state.q_rad.$axis
        time_s=$state.time_s; steps=$state.step_index; tip_world_m=$state.tip_world_m
        within_tolerance=([Math]::Abs($state.q_rad.$axis-$goal) -lt 0.005)} | ConvertTo-Json -Compress
    $null = Invoke-ArmStudioStepRequest @{op='close'}
} finally {
    try { $process.StandardInput.Close() } catch [System.IO.IOException] {}
    if (-not $process.WaitForExit(10000)) { $process.Kill(); $process.WaitForExit() }
    $process.Dispose()
}
