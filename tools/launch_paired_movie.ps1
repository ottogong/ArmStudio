param([string]$InstallRoot)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms

function Test-ArmStudioRuntime([string]$Directory) {
    foreach ($part in 'runtime\pythonw.exe','runtime\python.exe','sandbox-addon\sandbox\main.py','studio\paired_gamepad.py') {
        if (-not (Test-Path -LiteralPath (Join-Path $Directory $part) -PathType Leaf)) { return $false }
    }
    return $true
}

try {
    $picker = Join-Path $PSScriptRoot 'paired_movie_picker.py'
    foreach ($name in 'paired_movie_picker.py','render_paired_demo.py') {
        if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $name) -PathType Leaf)) {
            throw "缺少 $name。请把导出工具放在同一个目录中。"
        }
    }
    if (-not $InstallRoot) {
        $base = (Get-Item -LiteralPath $PSScriptRoot).Parent.Parent.FullName
        # 支持叠放在安装目录下、与当前版并列、以及源码树中的工具目录。
        if ($base) {
            if (Test-ArmStudioRuntime $base) { $InstallRoot = $base }
            foreach ($release in $base,(Join-Path $base 'releases\ArmStudio')) {
                if ($InstallRoot) { break }
                if (-not (Test-Path -LiteralPath $release -PathType Container)) { continue }
                $candidates = @(Get-ChildItem -LiteralPath $release -Directory -Filter '当前版-*' |
                    ForEach-Object { Join-Path $_.FullName 'ArmStudio' } |
                    Where-Object { Test-ArmStudioRuntime $_ })
                if ($candidates.Count -eq 1) { $InstallRoot = $candidates[0] }
                if ($candidates.Count -gt 0) { break }
            }
        }
        if (-not $InstallRoot) {
            $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
            $dialog.Description = '请选择包含 runtime 和 sandbox-addon 的 ArmStudio 安装目录'
            $dialog.ShowNewFolderButton = $false
            try {
                if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 0 }
                $InstallRoot = $dialog.SelectedPath
            } finally { $dialog.Dispose() }
        }
    }
    if (-not (Test-ArmStudioRuntime $InstallRoot)) {
        throw "所选目录缺少 ArmStudio 运行库或二维沙盒。请选择包含 runtime 和 sandbox-addon 的 ArmStudio 目录。"
    }
    $python = Join-Path (Get-Item -LiteralPath $InstallRoot).FullName 'runtime\pythonw.exe'
    Start-Process -FilePath $python -ArgumentList '-B','-X','utf8',('"' + $picker + '"') -WorkingDirectory $PSScriptRoot
} catch {
    [void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '无法打开回放导出')
    exit 1
}
