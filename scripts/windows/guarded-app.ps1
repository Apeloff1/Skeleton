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
    [ValidateSet('Open','Start','Stop','Status','Diagnose')][string]$Action = 'Open',
    [Parameter(Mandatory=$true)][string]$OperatorRoot,
    [Parameter(Mandatory=$true)][string]$ImagesEnv,
    [Parameter(Mandatory=$true)][string]$BuildReceipt,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$SourceRef,
    [string]$RepoRoot = (Join-Path $PSScriptRoot '..\..'),
    [ValidateRange(1,10000)][int]$SourceLimit = 10000
)
$ErrorActionPreference = 'Stop'
if ($Action -ne 'Diagnose' -and $PSBoundParameters.ContainsKey('SourceLimit')) {
    throw 'SourceLimit requires -Action Diagnose.'
}
$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$manager = Join-Path $repo 'scripts\manage_guarded_local.py'
$bootstrap = Join-Path $repo 'scripts\windows\SkeletonFirstInstall.psm1'
if (-not (Test-Path -LiteralPath $manager -PathType Leaf) -or -not (Test-Path -LiteralPath $bootstrap -PathType Leaf)) {
    throw 'The installed application runtime is missing. Run the maintained installer.'
}
# The guarded installer uses only the Python standard library. An all-users
# Python installation may have no checkout-local native Studio environment.
Import-Module -Name $bootstrap -Force
$venv = Join-Path $repo '.venv\Scripts\python.exe'
$runtime = if (Test-Path -LiteralPath $venv -PathType Leaf) {
    Find-SkeletonPython -Explicit $venv
} else {
    Find-SkeletonPython
}
if (-not $runtime) { throw 'Python 3.11 or newer is required for guarded application controls.' }
$python = $runtime.Path
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
$desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
if (-not (Test-Path -LiteralPath $docker -PathType Leaf)) { throw 'Docker Desktop is not installed.' }
$env:PATH = (Split-Path -Parent $docker) + ';' + $env:PATH
# Git is required only to verify the selected committed public installation.
$bundledGit = Get-ChildItem -LiteralPath (Join-Path $env:LOCALAPPDATA 'GitHubDesktop') -Directory -Filter 'app-*' -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'resources\app\git\cmd\git.exe' } |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if ($bundledGit) { $env:PATH = (Split-Path -Parent $bundledGit) + ';' + $env:PATH }
function Invoke-DockerDiagnostic([string]$Arguments) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $docker
    $info.Arguments = $Arguments
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { return $null }
        $outputTask = $process.StandardOutput.ReadToEndAsync()
        $errorTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(5000)) {
            $process.Kill()
            if (-not $process.WaitForExit(5000)) { throw 'The owned Docker diagnostic did not exit.' }
            return $null
        }
        if (-not $outputTask.Wait(1000) -or -not $errorTask.Wait(1000) -or $process.ExitCode -ne 0) { return $null }
        return $outputTask.Result.Trim()
    } finally { $process.Dispose() }
}
function Test-LocalDocker {
    # The context is local CLI metadata. Check it before even a diagnostic
    # daemon request, including on machines used for remote Docker work.
    $endpoint = Invoke-DockerDiagnostic 'context inspect --format "{{.Endpoints.docker.Host}}"'
    if ($endpoint -cnotmatch '^npipe:////\./pipe/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') {
        throw 'Select the local Docker Desktop Linux context in Docker Desktop before starting Skeleton.'
    }
    return (Invoke-DockerDiagnostic "--host $endpoint info --format `"{{.OSType}}`"") -ceq 'linux'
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
    $arguments = @('-I', '-S', $manager, $command, '--repository', $repo, '--source-ref', $SourceRef,
        '--images-env', $ImagesEnv, '--build-receipt', $BuildReceipt, '--operator-root', $OperatorRoot)
    if ($Action -eq 'Diagnose') { $arguments += @('--limit', [string]$SourceLimit) }
    $output = & $python @arguments
    if ($LASTEXITCODE -ne 0) {
        $output | Write-Output
        throw 'Guarded application is held. Its retained source and installation require review; no reset was attempted.'
    }
    $receipt = ($output -join "`n") | ConvertFrom-Json
    if ($receipt -isnot [pscustomobject] -or $receipt.schema -cne 'skeleton.guarded-local-lifecycle.v1' -or
        $receipt.action -cne $command -or $receipt.qualified -isnot [bool] -or $receipt.qualified) {
        throw 'The application lifecycle receipt was not recognized.'
    }
    $output | Write-Output
    if ($Action -eq 'Open') {
        if ($receipt.ready -isnot [bool] -or -not $receipt.ready) { throw 'The application is not currently ready.' }
        Start-Process 'http://127.0.0.1:3000/'
    }
} catch {
    Write-Error $_ -ErrorAction Continue
    exit 2
}
exit 0
