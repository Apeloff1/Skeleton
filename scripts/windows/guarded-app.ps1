<#
.SYNOPSIS
Start, open, inspect or stop an already installed full guarded application.
.DESCRIPTION
Only nonsecret source/build/installation paths belong in a shortcut. This
launcher never reads owner credentials, changes execution policy or creates an
installation. It opens the local app only after the canonical lifecycle command
observes current readiness.
#>
[CmdletBinding()]
param(
    [ValidateSet('Open','Start','Stop','Status')][string]$Action = 'Open',
    [Parameter(Mandatory=$true)][string]$OperatorRoot,
    [Parameter(Mandatory=$true)][string]$ImagesEnv,
    [Parameter(Mandatory=$true)][string]$BuildReceipt,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$SourceRef,
    [string]$RepoRoot = (Join-Path $PSScriptRoot '..\..')
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$python = Join-Path $repo '.venv\Scripts\python.exe'
$manager = Join-Path $repo 'scripts\manage_guarded_local.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or -not (Test-Path -LiteralPath $manager -PathType Leaf)) {
    throw 'The installed application runtime is missing. Run the maintained installer.'
}
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
$desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
if (-not (Test-Path -LiteralPath $docker -PathType Leaf)) { throw 'Docker Desktop is not installed.' }
$env:PATH = (Split-Path -Parent $docker) + ';' + $env:PATH
# Git is required only to verify the selected committed public installation.
$bundledGit = Get-ChildItem -LiteralPath (Join-Path $env:LOCALAPPDATA 'GitHubDesktop') -Directory -Filter 'app-*' -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'resources\app\git\cmd\git.exe' } |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if ($bundledGit) { $env:PATH = (Split-Path -Parent $bundledGit) + ';' + $env:PATH }
function Test-LocalDocker {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $docker
    $info.Arguments = 'info --format "{{.OSType}}"'
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { return $false }
        if (-not $process.WaitForExit(5000)) {
            $process.Kill()
            if (-not $process.WaitForExit(5000)) { throw 'The owned Docker diagnostic did not exit.' }
            return $false
        }
        return $process.ExitCode -eq 0 -and $process.StandardOutput.ReadToEnd().Trim() -eq 'linux'
    } finally { $process.Dispose() }
}
try {
    if ($Action -in @('Open','Start') -and -not (Test-LocalDocker)) {
        if (-not (Test-Path -LiteralPath $desktop -PathType Leaf)) { throw 'The installed Docker Desktop launcher is missing.' }
        Start-Process -FilePath $desktop
        $deadline = (Get-Date).AddSeconds(120)
        $available = $false
        do {
            Start-Sleep -Seconds 2
            $available = Test-LocalDocker
        } while (-not $available -and (Get-Date) -lt $deadline)
        if (-not $available) { throw 'Docker Linux runtime did not become available. Open Docker Desktop and inspect its status.' }
    }
    $command = if ($Action -eq 'Open') { 'start' } else { $Action.ToLowerInvariant() }
    $arguments = @($manager, $command, '--repository', $repo, '--source-ref', $SourceRef,
        '--images-env', $ImagesEnv, '--build-receipt', $BuildReceipt, '--operator-root', $OperatorRoot)
    $output = & $python @arguments
    if ($LASTEXITCODE -ne 0) {
        $output | Write-Output
        throw 'Guarded application is held. Its retained source and installation require review; no reset was attempted.'
    }
    $receipt = ($output -join "`n") | ConvertFrom-Json
    if ($receipt.schema -ne 'skeleton.guarded-local-lifecycle.v1' -or $receipt.action -ne $command -or $receipt.qualified -ne $false) {
        throw 'The application lifecycle receipt was not recognized.'
    }
    $output | Write-Output
    if ($Action -eq 'Open') {
        if ($receipt.ready -ne $true) { throw 'The application is not currently ready.' }
        Start-Process 'http://127.0.0.1:3000/'
    }
} catch {
    Write-Error $_ -ErrorAction Continue
    exit 2
}
exit 0
