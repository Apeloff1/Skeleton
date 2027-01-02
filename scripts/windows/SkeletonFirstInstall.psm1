<#
.SYNOPSIS
    Shared functions for the native Windows first install of Skeleton.

.DESCRIPTION
    Used by bootstrap.ps1 (one-command setup) and skeleton.ps1 (launcher).
    Compatible with Windows PowerShell 5.1 and PowerShell 7+. The functions are
    also loadable by PowerShell 7 on Linux/macOS so the same code is exercised
    by developer tests; DPAPI secret protection is Windows-only and other hosts
    fall back to an owner-only (0600) file.

    Nothing here prints a secret value. Downloads are pinned and verified by
    SHA-512 before extraction. All product steps are delegated to
    `python -m skeleton.app.windows_first_install`.
#>

Set-StrictMode -Version 3.0

$script:GodotRelease = '4.6-stable'
$script:GodotAssets = @{
    'windows-x64' = @{
        File   = 'Godot_v4.6-stable_win64.exe.zip'
        Sha512 = '3b2f0b4b3c490cb1a78db8fd2afc924412edab996b436c08e38957388976e9dfaf203cb50a8916036bc810f68da3dd6b9f16561e6549062ef225b4a97877081b'
        Binary = 'Godot_v4.6-stable_win64.exe'
    }
    'linux-x64'   = @{
        File   = 'Godot_v4.6-stable_linux.x86_64.zip'
        Sha512 = '0c1bc5e8dca8f892a9a5fd0628b742f399fbd520e5f0051ecac021c0aa4ea5a8f0d237c8ed6b767b2afda7f7a4b32001118f1b04a82e335a5e35b947a1217940'
        Binary = 'Godot_v4.6-stable_linux.x86_64'
    }
}
$script:MinPython = [version]'3.11'
$script:PythonWingetId = 'Python.Python.3.11'
$script:GitWingetId = 'Git.Git'
$script:DefaultPort = 8710
$script:SecretNames = @('GF_SEAL_SECRET', 'OPENAI_API_KEY')
$script:Providers = @('none', 'openai', 'local')

function Test-SkeletonIsWindows {
    [CmdletBinding()] param()
    if (Get-Variable -Name IsWindows -Scope Global -ErrorAction SilentlyContinue) {
        return [bool]$global:IsWindows
    }
    return $true  # Windows PowerShell 5.1 only runs on Windows.
}

function Write-SkeletonStep {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Message, [ValidateSet('step', 'ok', 'warn', 'fail', 'info')][string]$Kind = 'step')
    $prefix = @{ step = '==>'; ok = '[OK]'; warn = '[WARN]'; fail = '[FAIL]'; info = '   ' }[$Kind]
    $color = @{ step = 'Cyan'; ok = 'Green'; warn = 'Yellow'; fail = 'Red'; info = 'Gray' }[$Kind]
    Write-Host "$prefix $Message" -ForegroundColor $color
}

function Get-SkeletonPlatformKey {
    [CmdletBinding()] param()
    $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
    if ($arch -ne 'x64') { return $null }
    if (Test-SkeletonIsWindows) { return 'windows-x64' }
    if ($IsLinux) { return 'linux-x64' }
    return $null
}

function Get-SkeletonLayout {
    <# Per-user data layout. Override with -DataRoot or SKELETON_HOME. #>
    [CmdletBinding()] param([string]$DataRoot)
    if (-not $DataRoot) { $DataRoot = $env:SKELETON_HOME }
    if (-not $DataRoot) {
        if ($env:LOCALAPPDATA) { $DataRoot = Join-Path $env:LOCALAPPDATA 'Skeleton' }
        else { $DataRoot = Join-Path (Join-Path (Join-Path $HOME '.local') 'share') 'skeleton' }
    }
    $root = [System.IO.Path]::GetFullPath($DataRoot)
    [pscustomobject]@{
        Root    = $root
        Config  = Join-Path $root 'config'
        Tools   = Join-Path $root 'tools'
        Logs    = Join-Path $root 'logs'
        Games   = Join-Path $root 'games'
        Run     = Join-Path $root 'run'
        ConfigFile  = Join-Path (Join-Path $root 'config') 'config.json'
        SecretsFile = Join-Path (Join-Path $root 'config') 'secrets.json'
        PidFile     = Join-Path (Join-Path $root 'run') 'api.pid'
    }
}

function Set-SkeletonOwnerOnly {
    <# Restrict a file or directory to the current user (ACL on Windows, chmod elsewhere). #>
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Path)
    if (Test-SkeletonIsWindows) {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $isDir = Test-Path -LiteralPath $Path -PathType Container
        $grant = if ($isDir) { "${identity}:(OI)(CI)F" } else { "${identity}:F" }
        $out = & icacls.exe $Path /inheritance:r /grant:r $grant 2>&1
        if ($LASTEXITCODE -ne 0) { throw "icacls failed for ${Path}: $out" }
    }
    else {
        $mode = if (Test-Path -LiteralPath $Path -PathType Container) { '700' } else { '600' }
        & chmod $mode $Path | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "chmod failed for $Path" }
    }
}

function Initialize-SkeletonLayout {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    foreach ($dir in @($Layout.Root, $Layout.Config, $Layout.Tools, $Layout.Logs, $Layout.Games, $Layout.Run)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    Set-SkeletonOwnerOnly -Path $Layout.Config
    Set-SkeletonOwnerOnly -Path $Layout.Run  # holds the tokenised Studio link
}

function Test-SkeletonHost {
    <# Returns check objects for OS, PowerShell, architecture, disk space and long paths. #>
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout, [long]$MinFreeBytes = 4GB)
    $checks = New-Object System.Collections.Generic.List[object]
    $platformKey = Get-SkeletonPlatformKey
    $checks.Add([pscustomobject]@{ Id = 'platform'; Ok = [bool]$platformKey; Required = $true
            Detail = "$([System.Runtime.InteropServices.RuntimeInformation]::OSDescription) / $([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture)"
            Fix = 'Skeleton first install supports 64-bit Windows 10/11 (x64).' })
    $psOk = $PSVersionTable.PSVersion -ge [version]'5.1'
    $checks.Add([pscustomobject]@{ Id = 'powershell'; Ok = $psOk; Required = $true
            Detail = "PowerShell $($PSVersionTable.PSVersion)"; Fix = 'Use Windows PowerShell 5.1 or PowerShell 7.' })
    $probe = $Layout.Root
    while ($probe -and -not (Test-Path -LiteralPath $probe)) { $probe = Split-Path -Parent $probe }
    $free = $null
    try { $free = ([System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($probe))).AvailableFreeSpace } catch { $free = $null }
    $checks.Add([pscustomobject]@{ Id = 'disk'; Ok = ($null -eq $free -or $free -ge $MinFreeBytes); Required = $true
            Detail = $(if ($null -eq $free) { 'free space unknown' } else { '{0:N1} GiB free' -f ($free / 1GB) })
            Fix = 'Free at least 4 GiB for Python packages, Godot and generated games.' })
    if (Test-SkeletonIsWindows) {
        $long = $false
        try { $long = (Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -ErrorAction Stop).LongPathsEnabled -eq 1 } catch { $long = $false }
        $checks.Add([pscustomobject]@{ Id = 'long_paths'; Ok = $long; Required = $false
                Detail = $(if ($long) { 'Win32 long paths enabled' } else { 'Win32 long paths disabled' })
                Fix = 'Optional: enable long paths (admin): New-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force' })
    }
    return , $checks.ToArray()
}

function Get-SkeletonPythonVersion {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Exe, [string[]]$Prefix = @())
    try {
        # Windows PowerShell 5.1 strips embedded quotes when marshaling native
        # arguments. Keep this Python program quote-free for legacy passing.
        $out = & $Exe @Prefix -I -S -c 'import sys; print(sys.executable); print(sys.version.split()[0])' 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $lines = @($out)
        if ($lines.Count -lt 2) { return $null }
        # The Microsoft Store alias prints nothing and exits non-zero; real interpreters report both lines.
        return [pscustomobject]@{ Path = $lines[0].Trim(); Version = [version]$lines[1].Trim() }
    }
    catch { return $null }
}

function Find-SkeletonPython {
    <# Find Python >= 3.11: explicit path, py launcher (newest first), then PATH. #>
    [CmdletBinding()] param([string]$Explicit)
    $candidates = New-Object System.Collections.Generic.List[object]
    if ($Explicit) { $candidates.Add(@($Explicit, @())) }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($minor in '3.13', '3.12', '3.11', '3.14') { $candidates.Add(@('py', @("-$minor"))) }
    }
    foreach ($name in 'python', 'python3') {
        $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { $candidates.Add(@($cmd.Source, @())) }
    }
    foreach ($candidate in $candidates) {
        $found = Get-SkeletonPythonVersion -Exe $candidate[0] -Prefix $candidate[1]
        if ($found -and $found.Version -ge $script:MinPython) { return $found }
    }
    return $null
}

function Install-SkeletonWingetPackage {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Id)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget is not available. Install '$Id' manually (https://aka.ms/getwinget) and re-run."
    }
    Write-SkeletonStep "Installing $Id with winget (per-user)"
    & winget install --id $Id --exact --scope user --silent --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {  # 0x8A15002B: already installed
        throw "winget install $Id failed with exit code $LASTEXITCODE"
    }
    # Refresh PATH for this session so the new tools resolve without a new shell.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($machine, $user) | Where-Object { $_ }) -join ';'
}

function Get-SkeletonFileSha512 {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA512).Hash.ToLowerInvariant()
}

function Install-SkeletonGodot {
    <# Return the full pinned engine, whose physical process owns bounded proof. #>
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout, [string]$ArchivePath, [switch]$Force)
    $key = Get-SkeletonPlatformKey
    if (-not $key) { throw 'No pinned Godot build for this platform/architecture.' }
    $asset = $script:GodotAssets[$key]
    $dest = Join-Path $Layout.Tools "godot-$($script:GodotRelease)"
    $binary = Join-Path $dest $asset.Binary
    if ((Test-Path -LiteralPath $binary) -and -not $Force) { return $binary }
    $archive = $ArchivePath
    if (-not $archive) {
        $archive = Join-Path $Layout.Tools $asset.File
        if (-not (Test-Path -LiteralPath $archive) -or ((Get-SkeletonFileSha512 $archive) -ne $asset.Sha512)) {
            $url = "https://github.com/godotengine/godot/releases/download/$($script:GodotRelease)/$($asset.File)"
            Write-SkeletonStep "Downloading Godot $($script:GodotRelease) ($($asset.File))"
            $partial = "$archive.partial"
            $previous = $ProgressPreference
            $ProgressPreference = 'SilentlyContinue'
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -Uri $url -OutFile $partial -UseBasicParsing -MaximumRedirection 5
            }
            finally { $ProgressPreference = $previous }
            Move-Item -LiteralPath $partial -Destination $archive -Force
        }
    }
    $actual = Get-SkeletonFileSha512 $archive
    if ($actual -ne $asset.Sha512) {
        Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
        throw "Godot archive SHA-512 mismatch (expected $($asset.Sha512.Substring(0,16))..., got $($actual.Substring(0,16))...). The download was discarded."
    }
    $staging = "$dest.partial"
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
    Expand-Archive -LiteralPath $archive -DestinationPath $staging -Force
    if (-not (Test-Path -LiteralPath (Join-Path $staging $asset.Binary))) {
        Remove-Item -LiteralPath $staging -Recurse -Force
        throw "Godot archive did not contain $($asset.Binary)"
    }
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
    Move-Item -LiteralPath $staging -Destination $dest
    if (-not (Test-SkeletonIsWindows)) { & chmod +x $binary | Out-Null }
    return $binary
}

function Get-SkeletonVenvPython {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$RepoRoot)
    if (Test-SkeletonIsWindows) { return Join-Path $RepoRoot '.venv\Scripts\python.exe' }
    return Join-Path (Join-Path (Join-Path $RepoRoot '.venv') 'bin') 'python'
}

function ConvertTo-SkeletonConstraintFile {
    <#
    Turn a requirements file into a pip constraints file: pip rejects extras,
    editables and options in constraints, so keep only "name==version[; marker]".
    #>
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Requirements, [Parameter(Mandatory)][string]$Destination)
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($raw in Get-Content -LiteralPath $Requirements) {
        $line = ($raw -replace '\s+#.*$', '').Trim()
        if (-not $line -or $line.StartsWith('#') -or $line.StartsWith('-')) { continue }
        $line = $line -replace '\[[^\]]*\]', ''
        if ($line -match '^[A-Za-z0-9][A-Za-z0-9._-]*\s*==\s*[^\s;]+(\s*;.*)?$') { $out.Add($line) }
    }
    Set-Content -LiteralPath $Destination -Value $out -Encoding ASCII
    return $out.Count
}

function Initialize-SkeletonVenv {
    <# Install the canonical native root graph independently of the backend image. #>
    [CmdletBinding()] param([Parameter(Mandatory)][string]$RepoRoot, [Parameter(Mandatory)]$Python, [Parameter(Mandatory)]$Layout)
    $pinned = Join-Path (Join-Path (Join-Path $RepoRoot 'packaging') 'windows') 'native-constraints.txt'
    if (-not (Test-Path -LiteralPath $pinned -PathType Leaf)) {
        throw 'The required packaging\windows\native-constraints.txt is missing. Restore the complete source checkout before running bootstrap again.'
    }
    $venvPython = Get-SkeletonVenvPython -RepoRoot $RepoRoot
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Write-SkeletonStep "Creating virtual environment (.venv) with Python $($Python.Version)"
        & $Python.Path -m venv (Join-Path $RepoRoot '.venv') | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'python -m venv failed' }
    }
    $constraints = Join-Path $Layout.Run 'constraints.txt'
    Copy-Item -LiteralPath $pinned -Destination $constraints -Force
    Write-SkeletonStep 'Using the canonical native Windows dependency constraints' -Kind info
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '--require-virtualenv', '--constraint', $constraints)
    $pipArgs += @('--editable', "$($RepoRoot)[local-inference]")
    Write-SkeletonStep 'Installing Skeleton and pinned dependencies (first run takes a few minutes)'
    $previous = $env:PIP_DISABLE_PIP_VERSION_CHECK
    try {
        $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
        & $venvPython @pipArgs | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "pip install failed with exit code $LASTEXITCODE" }
    }
    finally { $env:PIP_DISABLE_PIP_VERSION_CHECK = $previous }
    return $venvPython
}

function Protect-SkeletonSecretText {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Plain)
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($Plain)
    if (Test-SkeletonIsWindows) {
        Add-Type -AssemblyName System.Security -ErrorAction SilentlyContinue
        $protected = [System.Security.Cryptography.ProtectedData]::Protect($bytes, [System.Text.Encoding]::UTF8.GetBytes('skeleton-first-install'), [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
        return 'dpapi:' + [Convert]::ToBase64String($protected)
    }
    return 'plain0600:' + [Convert]::ToBase64String($bytes)
}

function Unprotect-SkeletonSecretText {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Stored)
    if ($Stored.StartsWith('dpapi:')) {
        Add-Type -AssemblyName System.Security -ErrorAction SilentlyContinue
        $raw = [Convert]::FromBase64String($Stored.Substring(6))
        $plain = [System.Security.Cryptography.ProtectedData]::Unprotect($raw, [System.Text.Encoding]::UTF8.GetBytes('skeleton-first-install'), [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
        return [System.Text.Encoding]::UTF8.GetString($plain)
    }
    if ($Stored.StartsWith('plain0600:')) {
        return [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Stored.Substring(10)))
    }
    throw 'Unknown secret encoding in secrets.json'
}

function New-SkeletonRandomSecret {
    [CmdletBinding()] param([int]$Bytes = 32)
    $buffer = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return (($buffer | ForEach-Object { $_.ToString('x2') }) -join '')
}

function ConvertFrom-SkeletonSecureString {
    [CmdletBinding()] param([Parameter(Mandatory)][System.Security.SecureString]$Secure)
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

function Read-SkeletonSecretStore {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    $result = @{}
    if (-not (Test-Path -LiteralPath $Layout.SecretsFile)) { return $result }
    $doc = Get-Content -LiteralPath $Layout.SecretsFile -Raw | ConvertFrom-Json
    foreach ($property in $doc.values.PSObject.Properties) {
        if ($script:SecretNames -contains $property.Name) {
            $result[$property.Name] = Unprotect-SkeletonSecretText -Stored ([string]$property.Value)
        }
    }
    return $result
}

function Write-SkeletonSecretStore {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout, [Parameter(Mandatory)][hashtable]$Values)
    $stored = [ordered]@{}
    foreach ($name in ($Values.Keys | Sort-Object)) {
        if ($script:SecretNames -notcontains $name) { throw "Refusing to store unknown secret '$name'" }
        if ($Values[$name]) { $stored[$name] = Protect-SkeletonSecretText -Plain $Values[$name] }
    }
    $doc = [ordered]@{ schema = 'skeleton.windows_first_install.secrets.v1'; values = $stored }
    $tmp = "$($Layout.SecretsFile).tmp"
    ($doc | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $tmp -Encoding UTF8
    Set-SkeletonOwnerOnly -Path $tmp
    Move-Item -LiteralPath $tmp -Destination $Layout.SecretsFile -Force
}

function Get-SkeletonConfig {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    if (-not (Test-Path -LiteralPath $Layout.ConfigFile)) { return $null }
    return Get-Content -LiteralPath $Layout.ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Set-SkeletonConfig {
    <# Write non-secret config and (re)store secrets. An existing seal secret is preserved unless -RotateSeal. #>
    [CmdletBinding()] param(
        [Parameter(Mandatory)]$Layout,
        [Parameter(Mandatory)][string]$RepoRoot,
        [ValidateSet('none', 'openai', 'local')][string]$Provider = 'none',
        [string]$Model = '',
        [string]$OpenAIBaseUrl = '',
        [int]$Port = 8710,
        [string]$GodotPath = '',
        [System.Security.SecureString]$ApiKey,
        [switch]$RotateSeal
    )
    if ($Port -lt 1024 -or $Port -gt 65535) { throw 'Port must be between 1024 and 65535' }
    if ($OpenAIBaseUrl -and $OpenAIBaseUrl -notmatch '^https://') { throw 'OpenAI-compatible base URL must use https://' }
    $secrets = Read-SkeletonSecretStore -Layout $Layout
    if ($RotateSeal -or -not $secrets.ContainsKey('GF_SEAL_SECRET')) { $secrets['GF_SEAL_SECRET'] = New-SkeletonRandomSecret }
    if ($Provider -eq 'openai') {
        if ($ApiKey) { $secrets['OPENAI_API_KEY'] = ConvertFrom-SkeletonSecureString -Secure $ApiKey }
        if (-not $secrets.ContainsKey('OPENAI_API_KEY')) { throw 'Provider openai needs an API key (-ApiKey or OPENAI_API_KEY).' }
    }
    elseif ($secrets.ContainsKey('OPENAI_API_KEY')) { $secrets.Remove('OPENAI_API_KEY') }
    Write-SkeletonSecretStore -Layout $Layout -Values $secrets
    $config = [ordered]@{
        schema       = 'skeleton.windows_first_install.config.v1'
        repo_root    = $RepoRoot
        provider     = $Provider
        model        = $Model
        openai_base_url = $OpenAIBaseUrl
        port         = $Port
        godot        = $GodotPath
        games_dir    = $Layout.Games
        godot_release = $script:GodotRelease
        updated_utc  = [DateTime]::UtcNow.ToString('o')
    }
    $tmp = "$($Layout.ConfigFile).tmp"
    ($config | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $tmp -Encoding UTF8
    Move-Item -LiteralPath $tmp -Destination $Layout.ConfigFile -Force
    return [pscustomobject]$config
}

function Get-SkeletonChildEnvironment {
    <# Environment for the Python child processes. Contains secrets: never log it. #>
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    $config = Get-SkeletonConfig -Layout $Layout
    if (-not $config) { throw 'Skeleton is not configured yet. Run scripts\windows\bootstrap.ps1 first.' }
    $secrets = Read-SkeletonSecretStore -Layout $Layout
    $envMap = [ordered]@{
        SKELETON_HOME      = $Layout.Root
        SKELETON_GAMES_DIR = [string]$config.games_dir
        SKELETON_API_PORT  = [string]$config.port
        PYTHONUTF8         = '1'
        PYTHONIOENCODING   = 'utf-8'
        GF_SEAL_SECRET     = $secrets['GF_SEAL_SECRET']
        # Provider selection is owned by the private install config. A shell
        # that previously used hosted inference must not silently change a
        # no-model/local launch, model identity or secondary provider.
        AI_PROVIDER       = 'none'
        AI_MODEL          = ''
        OPENAI_API_KEY    = ''
        OPENAI_BASE_URL   = ''
        EMERGENT_LLM_KEY  = ''
        AI_SECONDARY_API_KEY  = ''
        AI_SECONDARY_BASE_URL = ''
        AI_SECONDARY_MODEL   = ''
        AI_VERIFICATION_MODEL = ''
        AI_LOCAL_GUARD_REQUIRED = ''
        AI_LOCAL_LEGACY_DEV_ACK = ''
        AI_DEPLOYMENT_ENV = ''
        JEEVES_LOCAL_ONLY = '0'
    }
    if ($config.godot) { $envMap['SKELETON_GODOT_BIN'] = [string]$config.godot }
    switch ([string]$config.provider) {
        'openai' {
            $envMap['AI_PROVIDER'] = 'openai'
            $envMap['OPENAI_API_KEY'] = $secrets['OPENAI_API_KEY']
            if ($config.model) { $envMap['AI_MODEL'] = [string]$config.model }
            if ($config.openai_base_url) { $envMap['OPENAI_BASE_URL'] = [string]$config.openai_base_url }
        }
        'local' {
            $envMap['AI_PROVIDER'] = 'local'
            $envMap['AI_LOCAL_GUARD_REQUIRED'] = '1'
            $envMap['JEEVES_LOCAL_ONLY'] = '1'
        }
        default { }
    }
    if ($config.provider -ne 'local') {
        foreach ($name in @('AI_LOCAL_MODEL_PATH', 'AI_LOCAL_DEPLOYMENT_PATH', 'AI_LOCAL_MODEL_CATALOG_PATH')) {
            $envMap[$name] = ''
        }
    }
    return $envMap
}

function Invoke-SkeletonWithEnvironment {
    <# Run a script block with temporary process environment variables, restoring them afterwards. #>
    [CmdletBinding()] param([Parameter(Mandatory)][System.Collections.IDictionary]$Environment, [Parameter(Mandatory)][scriptblock]$Script)
    $saved = @{}
    foreach ($name in $Environment.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, [string]$Environment[$name], 'Process')
    }
    try { return & $Script }
    finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
}

function Invoke-SkeletonPython {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$RepoRoot, [Parameter(Mandatory)]$Layout, [string[]]$Arguments = @())
    $py = Get-SkeletonVenvPython -RepoRoot $RepoRoot
    if (-not (Test-Path -LiteralPath $py)) { throw 'The .venv is missing. Run scripts\windows\bootstrap.ps1 first.' }
    $envMap = Get-SkeletonChildEnvironment -Layout $Layout
    Push-Location $RepoRoot
    try {
        Invoke-SkeletonWithEnvironment -Environment $envMap -Script {
            & $py -m skeleton.app.windows_first_install @Arguments
            $global:LASTEXITCODE = $LASTEXITCODE
        } | Out-Host
        return $global:LASTEXITCODE
    }
    finally { Pop-Location }
}

function Get-SkeletonNativeProcessIdentity {
    <# Observe the exact installed Python/module process; absence is never replaced by a process-name guess. #>
    [CmdletBinding()] param([Parameter(Mandatory)][int]$ProcessId, [Parameter(Mandatory)][string]$PythonPath)
    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
        $expected = [System.IO.Path]::GetFullPath($PythonPath)
        if (Test-SkeletonIsWindows) {
            $observation = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
            $executable = [string]$observation.ExecutablePath
            $command = [string]$observation.CommandLine
            if (-not [string]::Equals($executable, $expected, [StringComparison]::OrdinalIgnoreCase) -or
                $command.Length -gt 8192) { return $null }
            # Start-Process on Windows PowerShell 5.1 appends an ASCII space.
            # Only the grammar ignores it; custody hashes the original bytes.
            $grammar = $command.TrimEnd([char[]]@([char]32, [char]9))
            $suffix = ' -m skeleton.app.windows_first_install serve'
            if (-not $grammar.EndsWith($suffix, [StringComparison]::Ordinal)) { return $null }
            $prefix = $grammar.Substring(0, $grammar.Length - $suffix.Length)
            if (-not ([string]::Equals($prefix, $expected, [StringComparison]::OrdinalIgnoreCase) -or
                [string]::Equals($prefix, ('"' + $expected + '"'), [StringComparison]::OrdinalIgnoreCase))) { return $null }
        }
        else {
            $commandBytes = [System.IO.File]::ReadAllBytes("/proc/$ProcessId/cmdline")
            if ($commandBytes.Length -gt 8192) { return $null }
            $command = [System.Text.Encoding]::UTF8.GetString($commandBytes)
            $argv = @($command.Split([char]0) | Where-Object { $_ -ne '' })
            if ($argv.Count -ne 4 -or $argv[0] -cne $expected -or $argv[1] -cne '-m' -or
                $argv[2] -cne 'skeleton.app.windows_first_install' -or $argv[3] -cne 'serve') { return $null }
            $resolved = ([System.IO.FileInfo]::new($expected)).ResolveLinkTarget($true)
            $expectedExecutable = if ($resolved) { $resolved.FullName } else { $expected }
            $executable = [string]$proc.Path
            if ($executable -cne $expectedExecutable) { return $null }
        }
        $hasher = [System.Security.Cryptography.SHA256]::Create()
        try { $hash = $hasher.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($command)) }
        finally { $hasher.Dispose() }
        return [pscustomobject]@{
            schema = 'skeleton.windows-native-api-process.v1'; pid = $proc.Id
            started_utc = $proc.StartTime.ToUniversalTime().ToString('o'); python_path = $expected
            executable_path = $executable; command_sha256 = (($hash | ForEach-Object { $_.ToString('x2') }) -join '')
        }
    }
    catch { return $null }
}

function Get-SkeletonBasePythonPath {
    <# Bind the redirector target to this installed venv, not a receipt-supplied executable. #>
    [CmdletBinding()] param([Parameter(Mandatory)][string]$PythonPath)
    $configPath = Join-Path (Split-Path (Split-Path $PythonPath -Parent) -Parent) 'pyvenv.cfg'
    $info = Get-Item -LiteralPath $configPath -ErrorAction Stop
    if ($info.PSIsContainer -or $info.Length -gt 16384 -or
        ($info.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'The installed pyvenv.cfg is not a bounded regular file.' }
    $entries = @(Get-Content -LiteralPath $configPath -Encoding UTF8 | Where-Object { $_ -match '^executable\s*=' })
    if ($entries.Count -ne 1) { throw 'The installed pyvenv.cfg must name exactly one base executable.' }
    $base = ($entries[0] -replace '^executable\s*=\s*', '').Trim()
    if (-not [IO.Path]::IsPathRooted($base) -or -not (Test-Path -LiteralPath $base -PathType Leaf)) {
        throw 'The installed venv base executable is missing or not absolute.'
    }
    $base = [IO.Path]::GetFullPath($base)
    $reported = @(& $PythonPath -c 'import sys; print(sys._base_executable)' 2>$null)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or
        -not [string]::Equals([string]$reported[0], $base, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The actual installed venv does not attest its configured base executable.'
    }
    return $base
}

function Test-SkeletonNativeIdentityEqual {
    [CmdletBinding()] param($Expected, $Observed)
    try {
        $fields = @('command_sha256', 'executable_path', 'pid', 'python_path', 'schema', 'started_utc')
        foreach ($identity in @($Expected, $Observed)) {
            if ((@($identity.PSObject.Properties.Name | Sort-Object) -join ',') -cne ($fields -join ',') -or
                $identity.schema -cne 'skeleton.windows-native-api-process.v1' -or
                -not ($identity.pid -is [int] -or $identity.pid -is [long]) -or
                $identity.pid -le 0 -or $identity.pid -gt [int]::MaxValue) { return $false }
            foreach ($field in @('command_sha256', 'executable_path', 'python_path', 'schema', 'started_utc')) {
                if ($identity.$field -isnot [string]) { return $false }
            }
            if ($identity.command_sha256 -cnotmatch '^[a-f0-9]{64}$') { return $false }
        }
        foreach ($field in $fields) { if ($Expected.$field -cne $Observed.$field) { return $false } }
        return $true
    }
    catch { return $false }
}

function Get-SkeletonSystemConsoleHostPath {
    [CmdletBinding()] param()
    # This is the OS API's system directory, never an inherited WINDIR/PATH.
    if (-not [Environment]::SystemDirectory) { throw 'The OS system directory is unavailable.' }
    return Join-Path ([Environment]::SystemDirectory) 'conhost.exe'
}

function Test-SkeletonInfrastructureConsoleChild {
    [CmdletBinding()] param([Parameter(Mandatory)]$Observation, [Parameter(Mandatory)]$Launcher)
    $console = $null
    try {
        $expected = Get-SkeletonSystemConsoleHostPath
        if ($Observation.ExecutablePath -isnot [string] -or $Observation.CommandLine -isnot [string] -or
            -not [string]::Equals($Observation.ExecutablePath, $expected, [StringComparison]::OrdinalIgnoreCase) -or
            $Observation.CommandLine.Length -gt 8192 -or $Observation.ParentProcessId -ne $Launcher.Id) { return $false }
        $grammar = $Observation.CommandLine.TrimEnd([char[]]@([char]32, [char]9))
        $recognized = $false
        foreach ($prefix in @($expected, ('\??\' + $expected), ('"' + $expected + '"'), ('"\??\' + $expected + '"'))) {
            if ([string]::Equals($grammar, ($prefix + ' 0x4'), [StringComparison]::OrdinalIgnoreCase)) { $recognized = $true; break }
        }
        if (-not $recognized) { return $false }
        $console = Get-Process -Id $Observation.ProcessId -ErrorAction Stop
        $null = $console.Handle
        $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($console.Id)" -ErrorAction Stop
        if ($console.HasExited -or $console.StartTime.ToUniversalTime() -lt $Launcher.StartTime.ToUniversalTime() -or
            $current.ParentProcessId -ne $Launcher.Id -or
            -not [string]::Equals([string]$current.ExecutablePath, $expected, [StringComparison]::OrdinalIgnoreCase) -or
            [string]$current.CommandLine -cne $Observation.CommandLine) { return $false }
        return $true
    }
    catch { return $false }
    finally { if ($console) { $console.Dispose() } }
}

function Wait-SkeletonRedirectedApiChild {
    [CmdletBinding()] param([Parameter(Mandatory)]$Launcher, [Parameter(Mandatory)]$LauncherIdentity,
        [Parameter(Mandatory)][string]$BasePythonPath, [ValidateRange(1, 30000)][int]$TimeoutMilliseconds = 15000)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.ElapsedMilliseconds -lt $TimeoutMilliseconds) {
        $Launcher.Refresh()
        if ($Launcher.HasExited) { throw 'The verified Python launcher exited before runtime child admission.' }
        $children = @(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId = $($Launcher.Id)" -ErrorAction Stop)
        if ($children.Count -gt 2) { throw 'The Python launcher has an ambiguous child tree; custody was retained.' }
        $runtimeCandidates = New-Object System.Collections.Generic.List[object]
        $consoleCount = 0
        foreach ($observation in $children) {
            if (Test-SkeletonInfrastructureConsoleChild -Observation $observation -Launcher $Launcher) { $consoleCount++ }
            else { $runtimeCandidates.Add($observation) }
        }
        if ($runtimeCandidates.Count -gt 1 -or $consoleCount -gt 1) {
            throw 'The Python launcher has an ambiguous child tree; custody was retained.'
        }
        if ($runtimeCandidates.Count -eq 1) {
            $child = $null
            $admitted = $false
            try {
                $child = Get-Process -Id $runtimeCandidates[0].ProcessId -ErrorAction Stop
                $null = $child.Handle
                $identity = Get-SkeletonNativeProcessIdentity -ProcessId $child.Id -PythonPath $BasePythonPath
                $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($child.Id)" -ErrorAction Stop
                if (-not $identity -or $current.ParentProcessId -ne $Launcher.Id -or
                    $child.StartTime.ToUniversalTime().ToString('o') -cne $identity.started_utc -or
                    $child.StartTime.ToUniversalTime() -lt $Launcher.StartTime.ToUniversalTime() -or
                    $Launcher.StartTime.ToUniversalTime().ToString('o') -cne $LauncherIdentity.started_utc -or
                    $child.HasExited -or $Launcher.HasExited) {
                    throw 'The direct Python runtime child did not match the start-owned executable, command or generation.'
                }
                $admitted = $true
                return [pscustomobject]@{ Process = $child; Identity = $identity }
            }
            finally { if (-not $admitted -and $child) { $child.Dispose() } }
        }
        Start-Sleep -Milliseconds 100
    }
    throw 'The installed Python redirector did not expose one verified runtime child within 15 seconds; custody was retained.'
}

function Get-SkeletonV2ApiProcess {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout, [Parameter(Mandatory)]$Receipt)
    $runtime = $null
    $launcher = $null
    $verified = $false
    try {
        if ((@($Receipt.PSObject.Properties.Name | Sort-Object) -join ',') -cne 'api_port,launcher,pid,python_path,runtime,schema' -or
            $Receipt.schema -isnot [string] -or $Receipt.schema -cne 'skeleton.windows-native-api-process.v2' -or
            $Receipt.python_path -isnot [string] -or
            -not ($Receipt.pid -is [int] -or $Receipt.pid -is [long]) -or
            -not ($Receipt.api_port -is [int] -or $Receipt.api_port -is [long]) -or
            $Receipt.api_port -lt 1024 -or $Receipt.api_port -gt 65535 -or
            $Receipt.pid -ne $Receipt.runtime.pid -or $Receipt.pid -eq $Receipt.launcher.pid) { return $null }
        $config = Get-SkeletonConfig -Layout $Layout
        $python = Get-SkeletonVenvPython -RepoRoot ([string]$config.repo_root)
        if ($Receipt.python_path -cne $python) { return $null }
        if (-not (Test-SkeletonNativeIdentityEqual -Expected $Receipt.launcher -Observed $Receipt.launcher) -or
            $Receipt.launcher.python_path -cne $python -or $Receipt.launcher.executable_path -cne $python) { return $null }
        $base = Get-SkeletonBasePythonPath -PythonPath $python
        $runtime = Get-Process -Id $Receipt.runtime.pid -ErrorAction Stop
        $null = $runtime.Handle
        $observed = Get-SkeletonNativeProcessIdentity -ProcessId $runtime.Id -PythonPath $base
        if (-not (Test-SkeletonNativeIdentityEqual -Expected $Receipt.runtime -Observed $observed) -or
            $runtime.StartTime.ToUniversalTime().ToString('o') -cne $Receipt.runtime.started_utc -or $runtime.HasExited) { return $null }
        $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($runtime.Id)" -ErrorAction Stop
        if ($current.ParentProcessId -ne $Receipt.launcher.pid -or
            $runtime.StartTime.ToUniversalTime() -lt [DateTime]::Parse($Receipt.launcher.started_utc).ToUniversalTime()) { return $null }
        # A start-issued runtime identity survives the original redirector's
        # exit. A reused launcher PID never grants authority over its new owner.
        $launcher = Get-Process -Id $Receipt.launcher.pid -ErrorAction SilentlyContinue
        if ($launcher) {
            $null = $launcher.Handle
            if ($launcher.StartTime.ToUniversalTime().ToString('o') -ceq $Receipt.launcher.started_utc) {
                $observedLauncher = Get-SkeletonNativeProcessIdentity -ProcessId $launcher.Id -PythonPath $python
                if (-not (Test-SkeletonNativeIdentityEqual -Expected $Receipt.launcher -Observed $observedLauncher)) { return $null }
            }
            else { $launcher.Dispose(); $launcher = $null }
        }
        $runtime | Add-Member -NotePropertyName SkeletonLauncherProcess -NotePropertyValue $launcher -Force
        $runtime | Add-Member -NotePropertyName SkeletonProcessReceipt -NotePropertyValue $Receipt -Force
        $verified = $true
        return $runtime
    }
    catch { return $null }
    finally {
        if (-not $verified) {
            if ($runtime) { $runtime.Dispose() }
            if ($launcher) { $launcher.Dispose() }
        }
    }
}

function Write-SkeletonApiProcessReceipt {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout, [Parameter(Mandatory)]$Receipt, [switch]$Replace)
    $temporary = $Layout.PidFile + '.tmp-' + [guid]::NewGuid().ToString('n')
    try {
        $Receipt | ConvertTo-Json -Depth 4 -Compress | Set-Content -LiteralPath $temporary -Encoding UTF8
        Set-SkeletonOwnerOnly -Path $temporary
        if ($Replace) { [IO.File]::Replace($temporary, $Layout.PidFile, [NullString]::Value) }
        else { Move-Item -LiteralPath $temporary -Destination $Layout.PidFile }
    }
    finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
}

function ConvertFrom-SkeletonLegacyProcessReceipt {
    [CmdletBinding()] param([Parameter(Mandatory)][string]$Json)
    # Older PowerShell releases cannot disable JSON date conversion. Keep the
    # original seven fractional digits, including trailing zeroes, without ever
    # accepting a converted or localized DateTime as a process identity.
    $marker = [Guid]::NewGuid().ToString('N') + ':'
    $protected = [regex]::Replace($Json, '("started_utc"\s*:\s*")(?=[0-9]{4}-)', ('${1}' + $marker))
    $receipt = ConvertFrom-Json -InputObject $protected -ErrorAction Stop
    if ($null -eq $receipt) { return $null }
    foreach ($field in @('started_utc', 'launcher', 'runtime')) {
        if (-not $receipt.PSObject.Properties[$field]) { continue }
        $identity = if ($field -ceq 'started_utc') { $receipt } else { $receipt.$field }
        if ($null -eq $identity -or $identity.started_utc -isnot [string] -or
            -not $identity.started_utc.StartsWith($marker, [StringComparison]::Ordinal)) { return $null }
        $identity.started_utc = $identity.started_utc.Substring($marker.Length)
    }
    return $receipt
}

function Read-SkeletonApiProcessReceipt {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    try {
        if (-not (Test-Path -LiteralPath $Layout.PidFile -PathType Leaf) -or
            (Get-Item -LiteralPath $Layout.PidFile).Length -gt 16384) { return $null }
        $raw = Get-Content -LiteralPath $Layout.PidFile -Raw -Encoding UTF8
        # Reject top-level arrays even on shells that unwrap single-element
        # collections before the closed process receipt checks can see them.
        if ($raw -cnotmatch '\A\s*\{') { return $null }
        if ((Get-Command ConvertFrom-Json -CommandType Cmdlet).Parameters.ContainsKey('DateKind')) {
            return ConvertFrom-Json -InputObject $raw -DateKind String -ErrorAction Stop
        }
        return ConvertFrom-SkeletonLegacyProcessReceipt -Json $raw
    }
    catch { return $null }
}

function Get-SkeletonApiProcess {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    $receipt = Read-SkeletonApiProcessReceipt -Layout $Layout
    if ($receipt -and $receipt.PSObject.Properties['schema'] -and
        $receipt.schema -ceq 'skeleton.windows-native-api-process.v2') {
        return Get-SkeletonV2ApiProcess -Layout $Layout -Receipt $receipt
    }
    $proc = $null
    $verified = $false
    try {
        $names = @($receipt.PSObject.Properties.Name | Sort-Object)
        if (($names -join ',') -cne 'api_port,command_sha256,executable_path,pid,python_path,schema,started_utc' -or
            $receipt.schema -cne 'skeleton.windows-native-api-process.v1' -or
            -not ($receipt.pid -is [int] -or $receipt.pid -is [long]) -or
            $receipt.pid -le 0 -or $receipt.pid -gt [int]::MaxValue -or
            -not ($receipt.api_port -is [int] -or $receipt.api_port -is [long]) -or
            $receipt.api_port -lt 1024 -or $receipt.api_port -gt 65535) { return $null }
        $config = Get-SkeletonConfig -Layout $Layout
        $python = Get-SkeletonVenvPython -RepoRoot ([string]$config.repo_root)
        $proc = Get-Process -Id $receipt.pid -ErrorAction Stop
        # Retain the OS process handle before identity inspection. A later
        # stop operates on this observed process instead of reopening a PID.
        $null = $proc.Handle
        $observed = Get-SkeletonNativeProcessIdentity -ProcessId $receipt.pid -PythonPath $python
        if (-not $observed) { return $null }
        foreach ($field in $names) {
            if ($field -ceq 'api_port') { continue }  # Bound by the start-owned private environment receipt.
            if ($receipt.$field -cne $observed.$field) { return $null }
        }
        if ($proc.StartTime.ToUniversalTime().ToString('o') -cne $receipt.started_utc) { return $null }
        $verified = $true
        return $proc
    }
    catch { return $null }
    finally { if (-not $verified -and $proc -is [System.Diagnostics.Process]) { $proc.Dispose() } }
}

function Get-SkeletonApiIdentityFailure {
    <# Diagnostic only. Do not grant custody, reveal paths or log a receipt or command line. #>
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    $receipt = Read-SkeletonApiProcessReceipt -Layout $Layout
    if (-not $receipt -or -not $receipt.PSObject.Properties['schema']) { return 'The API receipt is unreadable or invalid.' }
    if ($receipt.schema -ceq 'skeleton.windows-native-api-launch-pending.v1') { return 'The Python launcher never completed API child verification.' }
    $runtime = $null
    try {
        $identity = if ($receipt.schema -ceq 'skeleton.windows-native-api-process.v2') { $receipt.runtime } else { $receipt }
        if (-not ($identity.pid -is [int] -or $identity.pid -is [long]) -or
            $identity.pid -le 0 -or $identity.pid -gt [int]::MaxValue) { return 'The recorded API PID is invalid.' }
        $runtime = Get-Process -Id $identity.pid -ErrorAction Stop
        if ($runtime.HasExited) { return 'The recorded API runtime has exited.' }
        if ($runtime.StartTime.ToUniversalTime().ToString('o') -cne $identity.started_utc) {
            return 'The recorded PID now belongs to a different process.'
        }
        return 'The recorded process is live but its installed Python, command or parent could not be verified.'
    }
    catch {
        if ($_.FullyQualifiedErrorId -like 'NoProcessFoundForGivenId,*') {
            return 'The recorded API runtime could not be found. Check whether the launching shell or job terminated it.'
        }
        return 'The recorded API process could not be inspected.'
    }
    finally { if ($runtime) { $runtime.Dispose() } }
}

function Start-SkeletonWindowsApiProcess {
    [CmdletBinding()] param([Parameter(Mandatory)][hashtable]$StartArgs,
        [Parameter(Mandatory)][System.Collections.IDictionary]$ChildEnvironment)
    # Start-Process uses CreateProcess with bInheritHandles=true, even when both
    # output streams are redirected to files. Inheriting the caller's pipe
    # handles keeps readers waiting for EOF after PowerShell exits. Hosts such
    # as Actions then terminate the entire step process tree, including the API.
    if (-not ('Skeleton.Native.PipeHandles' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace Skeleton.Native {
    public static class PipeHandles {
        [DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int stream);
        [DllImport("kernel32.dll")] public static extern uint GetFileType(IntPtr handle);
        [DllImport("kernel32.dll")] public static extern bool GetHandleInformation(IntPtr handle, out uint flags);
        [DllImport("kernel32.dll")] public static extern bool SetHandleInformation(IntPtr handle, uint mask, uint value);
    }
}
'@ -ErrorAction Stop
    }
    $changed = New-Object 'System.Collections.Generic.List[IntPtr]'
    try {
        foreach ($stream in @(-10, -11, -12)) {  # STD_INPUT, STD_OUTPUT, STD_ERROR
            $handle = [Skeleton.Native.PipeHandles]::GetStdHandle($stream)
            if ([Skeleton.Native.PipeHandles]::GetFileType($handle) -ne 3) { continue }  # FILE_TYPE_PIPE
            [uint32]$flags = 0
            if (-not [Skeleton.Native.PipeHandles]::GetHandleInformation($handle, [ref]$flags)) {
                throw 'Cannot inspect the launching shell pipe handles. No API process was started.'
            }
            if ($flags -band 1) {  # HANDLE_FLAG_INHERIT
                if (-not [Skeleton.Native.PipeHandles]::SetHandleInformation($handle, 1, 0)) {
                    throw 'Cannot isolate the launching shell pipes. No API process was started.'
                }
                $changed.Add($handle)
            }
        }
        return Invoke-SkeletonWithEnvironment -Environment $ChildEnvironment -Script { Start-Process @StartArgs -ErrorAction Stop }
    }
    finally {
        foreach ($handle in $changed) {
            if (-not [Skeleton.Native.PipeHandles]::SetHandleInformation($handle, 1, 1)) {
                Write-Warning 'Could not restore pipe inheritance for this shell. Reopen the shell before running more commands.'
            }
        }
    }
}

function Start-SkeletonApi {
    <# Start the loopback API in the background, logging to logs\api-*.log. Returns the process. #>
    [CmdletBinding()] param([Parameter(Mandatory)][string]$RepoRoot, [Parameter(Mandatory)]$Layout)
    $existing = Get-SkeletonApiProcess -Layout $Layout
    if ($existing) { return $existing }
    if (Test-Path -LiteralPath $Layout.PidFile) {
        # A previous release wrote only a numeric PID. Keep a live or unknown
        # record for explicit recovery; do not overwrite it or adopt its owner.
        $receipt = Read-SkeletonApiProcessReceipt -Layout $Layout
        if ($receipt -and $receipt.PSObject.Properties['schema'] -and
            $receipt.schema -ceq 'skeleton.windows-native-api-launch-pending.v1') {
            throw 'Prior launch child admission is incomplete. Its pending receipt was retained for explicit process recovery; a closed port cannot establish child exit.'
        }
        $oldId = 0
        $raw = if ($receipt -and $receipt.PSObject.Properties['pid']) { [string]$receipt.pid }
            else { (Get-Content -LiteralPath $Layout.PidFile -Raw).Trim() }
        if (-not [int]::TryParse($raw, [ref]$oldId) -or $oldId -le 0 -or
            (Get-Process -Id $oldId -ErrorAction SilentlyContinue)) {
            throw 'An unverified process record exists. Inspect the prior process and stop it manually before repairing run\api.pid; no process was stopped or adopted.'
        }
        $oldPort = 0
        if (-not $receipt -or -not $receipt.PSObject.Properties['api_port'] -or
            -not [int]::TryParse([string]$receipt.api_port, [ref]$oldPort) -or
            $oldPort -lt 1024 -or $oldPort -gt 65535 -or -not (Wait-SkeletonApiPortClosed -Port $oldPort)) {
            throw 'The prior API process is gone but its recorded port remains open or unverified. Its receipt was retained; inspect the prior child or conflicting listener manually.'
        }
        if ($receipt.schema -ceq 'skeleton.windows-native-api-process.v2') {
            $oldLauncher = Get-Process -Id $receipt.launcher.pid -ErrorAction SilentlyContinue
            if ($oldLauncher -and $oldLauncher.StartTime.ToUniversalTime().ToString('o') -ceq $receipt.launcher.started_utc) {
                throw 'The prior runtime exited but its original launcher remains live. Its receipt was retained.'
            }
        }
        Move-Item -LiteralPath $Layout.PidFile -Destination ($Layout.PidFile + '.stale-' + [guid]::NewGuid().ToString('n'))
    }
    $py = Get-SkeletonVenvPython -RepoRoot $RepoRoot
    if (-not (Test-Path -LiteralPath $py)) { throw 'The .venv is missing. Run scripts\windows\bootstrap.ps1 first.' }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $out = Join-Path $Layout.Logs "api-$stamp.out.log"
    $err = Join-Path $Layout.Logs "api-$stamp.err.log"
    $envMap = Get-SkeletonChildEnvironment -Layout $Layout
    $port = [int]$envMap['SKELETON_API_PORT']
    if (-not (Test-SkeletonApiPortClosed -Port $port)) {
        throw 'The selected API port is already open or unverified. No listener was adopted and no process was launched.'
    }
    $windowsHost = Test-SkeletonIsWindows
    $basePython = if ($windowsHost) { Get-SkeletonBasePythonPath -PythonPath $py } else { $null }
    $startArgs = @{
        FilePath               = $py
        ArgumentList           = @('-m', 'skeleton.app.windows_first_install', 'serve')
        WorkingDirectory       = $RepoRoot
        RedirectStandardOutput = $out
        RedirectStandardError  = $err
        PassThru               = $true
    }
    if ($windowsHost) {
        $startArgs['WindowStyle'] = 'Hidden'
        $proc = Start-SkeletonWindowsApiProcess -StartArgs $startArgs -ChildEnvironment $envMap
    }
    else { $proc = Invoke-SkeletonWithEnvironment -Environment $envMap -Script { Start-Process @startArgs } }
    $null = $proc.Handle
    $identity = Get-SkeletonNativeProcessIdentity -ProcessId $proc.Id -PythonPath $py
    if (-not $identity -or $proc.HasExited -or $proc.StartTime.ToUniversalTime().ToString('o') -cne $identity.started_utc) {
        throw 'The launched API process identity could not be verified. Inspect the install logs; no unrelated process will be stopped automatically.'
    }
    $initial = [ordered]@{}
    foreach ($field in $identity.PSObject.Properties) { $initial[$field.Name] = $field.Value }
    $initial['api_port'] = $port
    if ($windowsHost) { $initial['schema'] = 'skeleton.windows-native-api-launch-pending.v1' }
    Write-SkeletonApiProcessReceipt -Layout $Layout -Receipt $initial
    if ($windowsHost) {
        $child = Wait-SkeletonRedirectedApiChild -Launcher $proc -LauncherIdentity $identity -BasePythonPath $basePython
        $receipt = [ordered]@{
            schema = 'skeleton.windows-native-api-process.v2'; api_port = $port
            pid = $child.Process.Id; python_path = $py
            launcher = $identity; runtime = $child.Identity
        }
        Write-SkeletonApiProcessReceipt -Layout $Layout -Receipt $receipt -Replace
        $child.Process | Add-Member -NotePropertyName SkeletonLauncherProcess -NotePropertyValue $proc -Force
        $child.Process | Add-Member -NotePropertyName SkeletonProcessReceipt -NotePropertyValue ([pscustomobject]$receipt) -Force
        return $child.Process
    }
    return $proc
}

function Test-SkeletonApiPortClosed {
    <# Only an explicit loopback connection refusal proves closure; timeout/error is unknown. #>
    [CmdletBinding()] param([ValidateRange(1024, 65535)][int]$Port,
        [ValidateRange(1, 3000)][int]$TimeoutMilliseconds = 3000)
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $connection = $client.ConnectAsync('127.0.0.1', $Port)
        # Windows can take about two seconds to acknowledge a real refusal.
        # A shorter timed-out connect is unknown, not evidence of an open port.
        if (-not $connection.Wait($TimeoutMilliseconds)) { return $false }
        return $false  # A successful connection means a listener still owns the port.
    }
    catch {
        $failure = $_.Exception
        for ($depth = 0; $failure -and $depth -lt 5; $depth++) {
            if ($failure -is [Net.Sockets.SocketException]) {
                return $failure.SocketErrorCode -eq [Net.Sockets.SocketError]::ConnectionRefused
            }
            $failure = $failure.InnerException
        }
        return $false
    }
    finally { $client.Dispose() }
}

function Wait-SkeletonApiPortClosed {
    [CmdletBinding()] param([ValidateRange(1024, 65535)][int]$Port, [ValidateRange(1, 5000)][int]$TimeoutMilliseconds = 3000)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.ElapsedMilliseconds -lt $TimeoutMilliseconds) {
        $remaining = [int]($TimeoutMilliseconds - $clock.ElapsedMilliseconds)
        if ($remaining -le 0) { break }
        if (Test-SkeletonApiPortClosed -Port $Port -TimeoutMilliseconds ([Math]::Min(3000, $remaining))) { return $true }
        $remaining = [int]($TimeoutMilliseconds - $clock.ElapsedMilliseconds)
        if ($remaining -gt 0) { Start-Sleep -Milliseconds ([Math]::Min(100, $remaining)) }
    }
    return $false
}

function Stop-SkeletonApi {
    [CmdletBinding()] param([Parameter(Mandatory)]$Layout)
    $proc = Get-SkeletonApiProcess -Layout $Layout
    $receipt = Read-SkeletonApiProcessReceipt -Layout $Layout
    if (-not $proc -and $receipt -and $receipt.PSObject.Properties['schema'] -and
        $receipt.schema -ceq 'skeleton.windows-native-api-launch-pending.v1') {
        throw 'Prior launch child admission is incomplete. Its pending receipt was retained for explicit process recovery; no unverified child was stopped.'
    }
    if (-not $proc -and (Test-Path -LiteralPath $Layout.PidFile)) {
        $oldId = 0
        $raw = if ($receipt -and $receipt.PSObject.Properties['pid']) { [string]$receipt.pid }
            else { (Get-Content -LiteralPath $Layout.PidFile -Raw).Trim() }
        if ([int]::TryParse($raw, [ref]$oldId) -and $oldId -gt 0 -and
            (Get-Process -Id $oldId -ErrorAction SilentlyContinue)) {
            throw 'The recorded PID is live but does not match the installed API process. It was not stopped; inspect it manually.'
        }
    }
    if ($proc) {
        if ($receipt.schema -ceq 'skeleton.windows-native-api-process.v2') {
            if ($proc.PSObject.Properties.Name -notcontains 'SkeletonProcessReceipt' -or
                ($proc.SkeletonProcessReceipt | ConvertTo-Json -Depth 4 -Compress) -cne ($receipt | ConvertTo-Json -Depth 4 -Compress)) {
                throw 'The API receipt changed after process verification. No process was stopped; custody was retained.'
            }
        }
        $port = 0
        if (-not [int]::TryParse([string]$receipt.api_port, [ref]$port) -or $port -lt 1024 -or $port -gt 65535) {
            throw 'The recorded API port is invalid. The process receipt was retained; inspect the private install configuration.'
        }
        if ($receipt.schema -cne 'skeleton.windows-native-api-process.v2' -or -not $proc.HasExited) { $proc.Kill() }
        if (-not $proc.WaitForExit(10000)) {
            throw 'The tracked API process has not acknowledged exit. Its receipt was retained; inspect the process and logs before retrying.'
        }
        if ($receipt.schema -ceq 'skeleton.windows-native-api-process.v2' -and
            $proc.PSObject.Properties.Name -contains 'SkeletonLauncherProcess' -and $proc.SkeletonLauncherProcess) {
            $launcher = $proc.SkeletonLauncherProcess
            if (-not $launcher.WaitForExit(1000)) {
                # This is the separately verified retained handle, never a
                # process reopened by PID or a recursive process-tree kill.
                $launcher.Kill()
                if (-not $launcher.WaitForExit(10000)) {
                    throw 'The verified Python launcher has not acknowledged exit. Its receipt was retained.'
                }
            }
        }
        if (-not (Wait-SkeletonApiPortClosed -Port $port)) {
            throw 'The tracked launcher exited but the API port remains open or unverified. Its receipt was retained; inspect the prior API child or conflicting listener manually.'
        }
    }
    elseif ($receipt -and $receipt.PSObject.Properties['api_port'] -and
        $receipt.PSObject.Properties['schema'] -and $receipt.schema -cin @(
            'skeleton.windows-native-api-process.v1', 'skeleton.windows-native-api-process.v2',
            'skeleton.windows-native-api-launch-pending.v1')) {
        $port = 0
        if (-not [int]::TryParse([string]$receipt.api_port, [ref]$port) -or $port -lt 1024 -or $port -gt 65535 -or
            -not (Wait-SkeletonApiPortClosed -Port $port)) {
            throw 'The prior API process is gone but its port remains open or unverified. Its receipt was retained; inspect the prior child or conflicting listener manually.'
        }
        if ($receipt.schema -ceq 'skeleton.windows-native-api-process.v2') {
            $oldLauncher = Get-Process -Id $receipt.launcher.pid -ErrorAction SilentlyContinue
            if ($oldLauncher -and $oldLauncher.StartTime.ToUniversalTime().ToString('o') -ceq $receipt.launcher.started_utc) {
                throw 'The prior runtime exited but its original launcher remains live. Its receipt was retained.'
            }
        }
    }
    if ($receipt -and $receipt.PSObject.Properties['schema'] -and $receipt.schema -ceq 'skeleton.windows-native-api-process.v2' -and
        ($receipt | ConvertTo-Json -Depth 4 -Compress) -cne ((Read-SkeletonApiProcessReceipt -Layout $Layout) | ConvertTo-Json -Depth 4 -Compress)) {
        throw 'The API receipt was replaced during stop. The replacement receipt was retained.'
    }
    if (Test-Path -LiteralPath $Layout.PidFile) { Remove-Item -LiteralPath $Layout.PidFile -Force }
    return [bool]$proc
}

function Test-SkeletonApiLiveness {
    <# This is the canonical native liveness shape, not AI or application readiness. #>
    [CmdletBinding()] param($Response)
    try {
        if ($Response.StatusCode -ne 200 -or $Response.Content -isnot [string] -or
            $Response.Content.Length -gt 65536 -or [Text.Encoding]::UTF8.GetByteCount($Response.Content) -gt 65536) { return $false }
        $body = $Response.Content | ConvertFrom-Json
        if ($body -isnot [pscustomobject] -or $body.alive -isnot [bool] -or $body.alive -ne $true -or
            $body.application -isnot [pscustomobject]) { return $false }
        $app = $body.application
        if ($app.name -isnot [string] -or $app.name -cne 'Skeleton' -or
            $app.component -isnot [string] -or $app.component -cne 'engine' -or
            $app.ingress_prefix -isnot [string] -or $app.ingress_prefix -cne '/api/v1' -or
            $app.version -isnot [string] -or [string]::IsNullOrWhiteSpace($app.version) -or $app.version.Length -gt 128) { return $false }
        return $true
    }
    catch { return $false }
}

function Wait-SkeletonApi {
    <# Poll the known Skeleton liveness body; an arbitrary HTTP listener is not readiness. #>
    [CmdletBinding()] param([int]$Port = 8710, [int]$TimeoutSeconds = 90)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/v1/health/live" -UseBasicParsing -TimeoutSec 5 -MaximumRedirection 0
            if (Test-SkeletonApiLiveness -Response $response) { return $true }
        }
        catch { }  # Authentication failures, redirects and malformed bodies never certify startup.
        Start-Sleep -Milliseconds 750
    }
    return $false
}

Export-ModuleMember -Function *-Skeleton*
