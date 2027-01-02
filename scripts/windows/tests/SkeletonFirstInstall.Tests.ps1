#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
<#
    Pester 5 tests for SkeletonFirstInstall.psm1. Cross-platform cases run on any
    PowerShell 7 host; Windows-only cases (DPAPI, icacls) run on Windows.

        Invoke-Pester -Path scripts/windows/tests -Output Detailed
#>

BeforeAll {
    Import-Module (Join-Path (Join-Path $PSScriptRoot '..') 'SkeletonFirstInstall.psm1') -Force
    $script:OnWindows = Test-SkeletonIsWindows
}

Describe 'Get-SkeletonLayout' {
    It 'uses an explicit data root and derives every path from it' {
        $root = Join-Path $TestDrive 'data'
        $layout = Get-SkeletonLayout -DataRoot $root
        $layout.Root | Should -Be ([System.IO.Path]::GetFullPath($root))
        $layout.ConfigFile | Should -BeLike (Join-Path $layout.Config '*config.json')
        $layout.SecretsFile | Should -BeLike (Join-Path $layout.Config '*secrets.json')
        $layout.PidFile | Should -BeLike (Join-Path $layout.Run '*api.pid')
    }
    It 'honours SKELETON_HOME when no root is given' {
        $previous = $env:SKELETON_HOME
        try {
            $env:SKELETON_HOME = Join-Path $TestDrive 'from-env'
            (Get-SkeletonLayout).Root | Should -Be ([System.IO.Path]::GetFullPath($env:SKELETON_HOME))
        }
        finally { $env:SKELETON_HOME = $previous }
    }
}

Describe 'Initialize-SkeletonLayout' {
    It 'creates the folders and restricts config to the owner' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'init')
        Initialize-SkeletonLayout -Layout $layout
        foreach ($dir in $layout.Config, $layout.Tools, $layout.Logs, $layout.Games, $layout.Run) {
            Test-Path -LiteralPath $dir -PathType Container | Should -BeTrue
        }
        if ($script:OnWindows) {
            $rules = (Get-Acl -LiteralPath $layout.Config).Access
            ($rules | Where-Object { $_.IdentityReference -match 'Everyone|\\Users$' }) | Should -BeNullOrEmpty
            (Get-Acl -LiteralPath $layout.Config).AreAccessRulesProtected | Should -BeTrue
        }
        else {
            (& stat -c '%a' $layout.Config) | Should -Be '700'
        }
    }
}

Describe 'ConvertTo-SkeletonConstraintFile' {
    It 'keeps exact pins, strips extras, comments and options' {
        $req = Join-Path $TestDrive 'req.txt'
        @(
            '# comment', '', '-r other.txt', '-e .', 'fastapi==0.162.0',
            'uvicorn[standard]==0.54.0   # inline', 'loose>=1.0', 'pywin32==311; sys_platform == "win32"'
        ) | Set-Content -LiteralPath $req
        $out = Join-Path $TestDrive 'c.txt'
        $count = ConvertTo-SkeletonConstraintFile -Requirements $req -Destination $out
        $count | Should -Be 3
        $lines = Get-Content -LiteralPath $out
        $lines | Should -Contain 'fastapi==0.162.0'
        $lines | Should -Contain 'uvicorn==0.54.0'
        $lines | Should -Contain 'pywin32==311; sys_platform == "win32"'
        ($lines -join "`n") | Should -Not -Match '\[|loose|^-'
    }
}

Describe 'Canonical native dependency installation' {
    It 'denies a missing native constraint file before creating a virtual environment' {
        $repo = Join-Path $TestDrive 'incomplete-source'
        New-Item -ItemType Directory -Path $repo | Out-Null
        $layout = [pscustomobject]@{ Run = (Join-Path $TestDrive 'unused-run') }
        { Initialize-SkeletonVenv -RepoRoot $repo -Python ([pscustomobject]@{ Path = 'unavailable-python'; Version = '3.11.9' }) -Layout $layout } |
            Should -Throw '*native-constraints.txt is missing*'
        Test-Path -LiteralPath (Join-Path $repo '.venv') | Should -BeFalse
        Test-Path -LiteralPath $layout.Run | Should -BeFalse
    }
    It 'passes canonical native constraints and local-inference to pip without backend graph coupling' {
        $source = (Resolve-Path (Join-Path (Join-Path (Join-Path $PSScriptRoot '..') '..') '..')).Path
        $repo = Join-Path $TestDrive 'source with spaces [copy]'
        $packaging = Join-Path (Join-Path $repo 'packaging') 'windows'
        $backend = Join-Path $repo 'backend'
        $run = Join-Path $TestDrive 'native-run'
        New-Item -ItemType Directory -Path $packaging, $backend, $run -Force | Out-Null
        $canonical = Join-Path (Join-Path (Join-Path $source 'packaging') 'windows') 'native-constraints.txt'
        Copy-Item -LiteralPath $canonical -Destination (Join-Path $packaging 'native-constraints.txt')
        Set-Content -LiteralPath (Join-Path $backend 'requirements.txt') -Value 'bcrypt==4.3.0' -Encoding ASCII
        $fakePython = Join-Path $TestDrive 'capture-pip.ps1'
        @'
ConvertTo-Json -InputObject @($args) -Compress | Set-Content -LiteralPath $env:SKELETON_TEST_PIP_ARGUMENTS -Encoding UTF8
$global:LASTEXITCODE = 0
'@ | Set-Content -LiteralPath $fakePython -Encoding ASCII
        $prior = $env:SKELETON_TEST_PIP_ARGUMENTS
        try {
            $env:SKELETON_TEST_PIP_ARGUMENTS = Join-Path $TestDrive 'pip-arguments.json'
            InModuleScope SkeletonFirstInstall -Parameters @{ repo = $repo; fakePython = $fakePython; run = $run } {
                param($repo, $fakePython, $run)
                $script:nativeTestPython = $fakePython
                Mock Get-SkeletonVenvPython { $script:nativeTestPython }
                Initialize-SkeletonVenv -RepoRoot $repo -Python ([pscustomobject]@{ Path = 'unused'; Version = '3.11.9' }) -Layout ([pscustomobject]@{ Run = $run }) |
                    Should -BeExactly $fakePython
            }
            $arguments = Get-Content -LiteralPath $env:SKELETON_TEST_PIP_ARGUMENTS -Raw | ConvertFrom-Json
            $arguments | Should -Contain '--require-virtualenv'
            $arguments[([Array]::IndexOf($arguments, '--editable') + 1)] | Should -BeExactly "$($repo)[local-inference]"
            $arguments[([Array]::IndexOf($arguments, '--constraint') + 1)] | Should -BeExactly (Join-Path $run 'constraints.txt')
            (Get-FileHash -LiteralPath (Join-Path $run 'constraints.txt')).Hash | Should -BeExactly (Get-FileHash -LiteralPath $canonical).Hash
        }
        finally { $env:SKELETON_TEST_PIP_ARGUMENTS = $prior }
    }
}

Describe 'Secret protection' {
    It 'round-trips a secret without storing the plain value' {
        $plain = 'sk-test-' + (New-SkeletonRandomSecret -Bytes 8)
        $stored = Protect-SkeletonSecretText -Plain $plain
        $stored | Should -Not -BeLike "*$plain*"
        if ($script:OnWindows) { $stored | Should -BeLike 'dpapi:*' } else { $stored | Should -BeLike 'plain0600:*' }
        Unprotect-SkeletonSecretText -Stored $stored | Should -Be $plain
    }
    It 'rejects unknown encodings' {
        { Unprotect-SkeletonSecretText -Stored 'rot13:abc' } | Should -Throw '*Unknown secret encoding*'
    }
    It 'generates 256-bit hex secrets that differ' {
        $a = New-SkeletonRandomSecret
        $b = New-SkeletonRandomSecret
        $a | Should -Match '^[0-9a-f]{64}$'
        $a | Should -Not -Be $b
    }
}

Describe 'Set-SkeletonConfig' {
    BeforeEach {
        $script:layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive ([guid]::NewGuid().ToString('n')))
        Initialize-SkeletonLayout -Layout $script:layout
    }
    It 'writes non-secret config and a protected seal secret' {
        $config = Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider none -Port 8799
        $config.provider | Should -Be 'none'
        $config.port | Should -Be 8799
        $raw = Get-Content -LiteralPath $script:layout.ConfigFile -Raw
        $raw | Should -Not -Match 'GF_SEAL_SECRET'
        $secrets = Read-SkeletonSecretStore -Layout $script:layout
        $secrets['GF_SEAL_SECRET'] | Should -Match '^[0-9a-f]{64}$'
        (Get-Content -LiteralPath $script:layout.SecretsFile -Raw) | Should -Not -Match $secrets['GF_SEAL_SECRET']
    }
    It 'keeps the seal secret across re-runs unless rotated' {
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive | Out-Null
        $first = (Read-SkeletonSecretStore -Layout $script:layout)['GF_SEAL_SECRET']
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive | Out-Null
        (Read-SkeletonSecretStore -Layout $script:layout)['GF_SEAL_SECRET'] | Should -Be $first
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -RotateSeal | Out-Null
        (Read-SkeletonSecretStore -Layout $script:layout)['GF_SEAL_SECRET'] | Should -Not -Be $first
    }
    It 'requires a key for openai and drops it when switching back to none' {
        { Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider openai } | Should -Throw '*API key*'
        $key = ConvertTo-SecureString 'sk-unit-test-key' -AsPlainText -Force
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider openai -Model 'gpt-5.5' -ApiKey $key | Out-Null
        (Get-Content -LiteralPath $script:layout.SecretsFile -Raw) | Should -Not -Match 'sk-unit-test-key'
        $envMap = Get-SkeletonChildEnvironment -Layout $script:layout
        $envMap['AI_PROVIDER'] | Should -Be 'openai'
        $envMap['OPENAI_API_KEY'] | Should -Be 'sk-unit-test-key'
        $envMap['AI_MODEL'] | Should -Be 'gpt-5.5'
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider none | Out-Null
        (Read-SkeletonSecretStore -Layout $script:layout).ContainsKey('OPENAI_API_KEY') | Should -BeFalse
        (Get-SkeletonChildEnvironment -Layout $script:layout)['AI_PROVIDER'] | Should -Be 'none'
    }
    It 'rejects insecure base URLs and privileged ports' {
        { Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -OpenAIBaseUrl 'http://example.test' } | Should -Throw '*https*'
        { Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Port 80 } | Should -Throw '*Port*'
    }
    It 'refuses to store unknown secret names' {
        { Write-SkeletonSecretStore -Layout $script:layout -Values @{ AWS_SECRET = 'x' } } | Should -Throw '*unknown secret*'
    }
}

Describe 'Configured provider environment custody' {
    BeforeEach {
        $script:layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive ([guid]::NewGuid().ToString('n')))
        Initialize-SkeletonLayout -Layout $script:layout
    }
    It 'isolates none from inherited hosted credentials and restores the parent environment' {
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider none | Out-Null
        $ambient = @{
            AI_PROVIDER = 'openai'; OPENAI_API_KEY = 'inherited-private-key'; OPENAI_BASE_URL = 'https://old.example.test'
            AI_MODEL = 'ambient-model'; AI_SECONDARY_API_KEY = 'inherited-secondary'; AI_SECONDARY_BASE_URL = 'https://other.example.test'
            AI_SECONDARY_MODEL = 'ambient-secondary'; AI_VERIFICATION_MODEL = 'ambient-verifier'; EMERGENT_LLM_KEY = 'ambient-emergent'
            AI_LOCAL_MODEL_PATH = 'ambient-model.json'; AI_LOCAL_LEGACY_DEV_ACK = 'unsafe-local-dev-only'; AI_DEPLOYMENT_ENV = 'development'
        }
        Invoke-SkeletonWithEnvironment -Environment $ambient -Script {
            $child = Get-SkeletonChildEnvironment -Layout $script:layout
            Invoke-SkeletonWithEnvironment -Environment $child -Script {
                $env:AI_PROVIDER | Should -Be 'none'
                foreach ($name in @('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'AI_MODEL', 'AI_SECONDARY_API_KEY',
                    'AI_SECONDARY_BASE_URL', 'AI_SECONDARY_MODEL', 'AI_VERIFICATION_MODEL', 'EMERGENT_LLM_KEY',
                    'AI_LOCAL_MODEL_PATH', 'AI_LOCAL_LEGACY_DEV_ACK', 'AI_DEPLOYMENT_ENV')) {
                    [Environment]::GetEnvironmentVariable($name, 'Process') | Should -BeNullOrEmpty
                }
            }
            $env:OPENAI_API_KEY | Should -Be 'inherited-private-key'
            $env:AI_PROVIDER | Should -Be 'openai'
        }
    }
    It 'retains explicit local artifact paths while requiring guard and denying inherited hosted routes' {
        Set-SkeletonConfig -Layout $script:layout -RepoRoot $TestDrive -Provider local | Out-Null
        Invoke-SkeletonWithEnvironment -Environment @{
            AI_LOCAL_DEPLOYMENT_PATH = 'operator-pinned-deployment.json'; OPENAI_API_KEY = 'ambient-key'
            AI_SECONDARY_API_KEY = 'ambient-secondary'; AI_LOCAL_GUARD_REQUIRED = '0'; AI_DEPLOYMENT_ENV = 'development'
            AI_LOCAL_LEGACY_DEV_ACK = 'unsafe-local-dev-only'
        } -Script {
            Invoke-SkeletonWithEnvironment -Environment (Get-SkeletonChildEnvironment -Layout $script:layout) -Script {
                $env:AI_PROVIDER | Should -Be 'local'
                $env:JEEVES_LOCAL_ONLY | Should -Be '1'
                $env:AI_LOCAL_GUARD_REQUIRED | Should -Be '1'
                $env:AI_LOCAL_DEPLOYMENT_PATH | Should -Be 'operator-pinned-deployment.json'
                $env:OPENAI_API_KEY | Should -BeNullOrEmpty
                $env:AI_SECONDARY_API_KEY | Should -BeNullOrEmpty
                $env:AI_LOCAL_LEGACY_DEV_ACK | Should -BeNullOrEmpty
                $env:AI_DEPLOYMENT_ENV | Should -BeNullOrEmpty
            }
        }
    }
}

Describe 'Wait-SkeletonApi startup identity' {
    It 'rejects a foreign listener before accepting the actual Skeleton liveness body' {
        InModuleScope SkeletonFirstInstall {
            $script:probeCalls = 0
            Mock Start-Sleep { }
            Mock Invoke-WebRequest {
                $script:probeCalls++
                if ($script:probeCalls -eq 1) {
                    return [pscustomobject]@{ StatusCode = 200; Content = '{"alive":true,"application":{"name":"Other App","version":"16.0.0","component":"engine","ingress_prefix":"/api/v1"}}' }
                }
                return [pscustomobject]@{ StatusCode = 200; Content = '{"alive":true,"application":{"name":"Skeleton","version":"16.0.0","component":"engine","ingress_prefix":"/api/v1"}}' }
            }
            Wait-SkeletonApi -Port 8799 -TimeoutSeconds 2 | Should -BeTrue
            $script:probeCalls | Should -Be 2
            Should -Invoke Invoke-WebRequest -Times 2 -ParameterFilter { $MaximumRedirection -eq 0 }
        }
    }
    It 'does not accept an authentication failure as startup success' {
        InModuleScope SkeletonFirstInstall {
            $script:probeCalls = 0
            Mock Start-Sleep { }
            Mock Invoke-WebRequest {
                $script:probeCalls++
                if ($script:probeCalls -eq 1) { throw [Net.WebException]::new('HTTP 401') }
                return [pscustomobject]@{ StatusCode = 200; Content = '{"alive":true,"application":{"name":"Skeleton","version":"16.0.0","component":"engine","ingress_prefix":"/api/v1"}}' }
            }
            Wait-SkeletonApi -Port 8799 -TimeoutSeconds 2 | Should -BeTrue
            $script:probeCalls | Should -Be 2
        }
    }
}

Describe 'Native API stop acknowledgement' {
    It 'preserves recovery custody when <scenario>' -TestCases @(
        @{ scenario = 'the exact process has not exited'; exitAcknowledged = $false; portClosed = $true; message = '*not acknowledged exit*' },
        @{ scenario = 'the launcher exited but the API listener remains'; exitAcknowledged = $true; portClosed = $false; message = '*port remains open or unverified*' }
    ) {
        param($scenario, $exitAcknowledged, $portClosed, $message)
        InModuleScope SkeletonFirstInstall -Parameters @{ exitAcknowledged = $exitAcknowledged; portClosed = $portClosed; message = $message } {
            param($exitAcknowledged, $portClosed, $message)
            $script:stopExitAcknowledged = $exitAcknowledged
            $script:stopPortClosed = $portClosed
            $script:ownedProcess = [pscustomobject]@{ Id = 731 }
            $script:ownedProcess | Add-Member -MemberType ScriptMethod -Name Kill -Value { }
            $script:ownedProcess | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { param($timeout) return $script:stopExitAcknowledged }
            Mock Get-SkeletonApiProcess { $script:ownedProcess }
            Mock Read-SkeletonApiProcessReceipt { [pscustomobject]@{ schema = 'skeleton.windows-native-api-process.v1'; pid = 731; api_port = 8877 } }
            Mock Get-SkeletonConfig { [pscustomobject]@{ port = 9999 } }
            Mock Wait-SkeletonApiPortClosed { return $script:stopPortClosed }
            Mock Remove-Item { }
            { Stop-SkeletonApi -Layout ([pscustomobject]@{ PidFile = 'owned-receipt' }) } | Should -Throw -ExpectedMessage $message
            Should -Invoke Remove-Item -Times 0
            Should -Invoke Get-SkeletonConfig -Times 0
            if ($exitAcknowledged) {
                Should -Invoke Wait-SkeletonApiPortClosed -Times 1 -ParameterFilter { $Port -eq 8877 }
            }
            else { Should -Invoke Wait-SkeletonApiPortClosed -Times 0 }
        }
    }
    It 'keeps a dead launcher receipt when an unverified prior child still owns the recorded port' {
        InModuleScope SkeletonFirstInstall {
            Mock Get-SkeletonApiProcess { return $null }
            Mock Read-SkeletonApiProcessReceipt { [pscustomobject]@{ schema = 'skeleton.windows-native-api-process.v1'; pid = 731; api_port = 8877 } }
            Mock Test-Path { return $true }
            Mock Get-Process { return $null }
            Mock Wait-SkeletonApiPortClosed { return $false }
            Mock Remove-Item { }
            { Stop-SkeletonApi -Layout ([pscustomobject]@{ PidFile = 'owned-receipt' }) } | Should -Throw '*prior API process is gone*'
            Should -Invoke Remove-Item -Times 0
            Should -Invoke Wait-SkeletonApiPortClosed -Times 1 -ParameterFilter { $Port -eq 8877 }
        }
    }
    It 'distinguishes a real loopback listener from an observed closed port' {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        $port = $listener.LocalEndpoint.Port
        try { Test-SkeletonApiPortClosed -Port $port | Should -BeFalse }
        finally { $listener.Stop() }
        Wait-SkeletonApiPortClosed -Port $port | Should -BeTrue
    }
}

Describe 'Invoke-SkeletonWithEnvironment' {
    It 'sets variables only for the block and restores them' {
        $env:SKELETON_PESTER_PROBE = 'before'
        $seen = Invoke-SkeletonWithEnvironment -Environment @{ SKELETON_PESTER_PROBE = 'inside'; SKELETON_PESTER_NEW = '1' } -Script {
            "$env:SKELETON_PESTER_PROBE|$env:SKELETON_PESTER_NEW"
        }
        $seen | Should -Be 'inside|1'
        $env:SKELETON_PESTER_PROBE | Should -Be 'before'
        $env:SKELETON_PESTER_NEW | Should -BeNullOrEmpty
        Remove-Item Env:SKELETON_PESTER_PROBE
    }
}

Describe 'Find-SkeletonPython' {
    It 'detects a real interpreter with legacy native argument passing' {
        $python = Get-Command python, python3 -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $python) { Set-ItResult -Skipped -Because 'A real Python interpreter is required'; return }
        $priorMode = Get-Variable PSNativeCommandArgumentPassing -Scope Global -ErrorAction SilentlyContinue
        $priorValue = if ($priorMode) { $priorMode.Value } else { $null }
        try {
            # PowerShell 5.1 always uses this mode. Modern PowerShell must also
            # exercise it so CI cannot hide an old-host quoting regression.
            $global:PSNativeCommandArgumentPassing = 'Legacy'
            $found = Get-SkeletonPythonVersion -Exe $python.Source
            $found | Should -Not -BeNullOrEmpty
            $found.Version | Should -BeGreaterOrEqual ([version]'3.11')
            (Resolve-Path -LiteralPath $found.Path).Path | Should -BeExactly (Resolve-Path -LiteralPath $python.Source).Path
        }
        finally {
            if ($priorMode) { $global:PSNativeCommandArgumentPassing = $priorValue }
            else { Remove-Variable PSNativeCommandArgumentPassing -Scope Global -ErrorAction SilentlyContinue }
        }
    }
    It 'finds an interpreter of at least 3.11 or returns null' {
        $found = Find-SkeletonPython
        if ($found) { $found.Version | Should -BeGreaterOrEqual ([version]'3.11') }
    }
    It 'rejects a path that is not Python' {
        Get-SkeletonPythonVersion -Exe (Join-Path $TestDrive 'nope.exe') | Should -BeNullOrEmpty
    }
}

Describe 'Install-SkeletonGodot' {
    It 'refuses an archive whose SHA-512 does not match the pin' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'godot')
        Initialize-SkeletonLayout -Layout $layout
        $fake = Join-Path $TestDrive 'fake-godot.zip'
        Set-Content -LiteralPath $fake -Value 'not godot'
        { Install-SkeletonGodot -Layout $layout -ArchivePath $fake } | Should -Throw '*SHA-512 mismatch*'
        Get-ChildItem -LiteralPath $layout.Tools -Directory | Should -BeNullOrEmpty
    }
}

Describe 'Test-SkeletonHost' {
    It 'reports platform, PowerShell and disk checks' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'host')
        $checks = Test-SkeletonHost -Layout $layout
        ($checks | ForEach-Object Id) | Should -Contain 'platform'
        ($checks | ForEach-Object Id) | Should -Contain 'powershell'
        ($checks | ForEach-Object Id) | Should -Contain 'disk'
        ($checks | Where-Object Id -eq 'powershell').Ok | Should -BeTrue
    }
}

Describe 'API process tracking' {
    It 'ignores a stale or foreign pid file' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'pid')
        Initialize-SkeletonLayout -Layout $layout
        Set-Content -LiteralPath $layout.PidFile -Value $PID
        Get-SkeletonApiProcess -Layout $layout | Should -BeNullOrEmpty   # this pwsh is not python
        { Stop-SkeletonApi -Layout $layout } | Should -Throw '*not stopped*'
        Test-Path -LiteralPath $layout.PidFile | Should -BeTrue
        Set-Content -LiteralPath $layout.PidFile -Value 'garbage'
        Get-SkeletonApiProcess -Layout $layout | Should -BeNullOrEmpty
        Stop-SkeletonApi -Layout $layout | Should -BeFalse
        Test-Path -LiteralPath $layout.PidFile | Should -BeFalse
    }
    It 'preserves a live unrelated Python process even if its PID and start time were copied into a receipt' {
        $repo = (Resolve-Path (Join-Path (Join-Path (Join-Path $PSScriptRoot '..') '..') '..')).Path
        $python = Get-SkeletonVenvPython -RepoRoot $repo
        if (-not (Test-Path -LiteralPath $python)) { Set-ItResult -Skipped -Because 'The installed .venv is required for the real process negative'; return }
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'foreign-python')
        Initialize-SkeletonLayout -Layout $layout
        Set-SkeletonConfig -Layout $layout -RepoRoot $repo -Provider none | Out-Null
        $scriptPath = Join-Path $TestDrive 'unrelated-python.py'
        Set-Content -LiteralPath $scriptPath -Value 'import time; time.sleep(60)' -Encoding ASCII
        $foreign = Start-Process -FilePath $python -ArgumentList ('"' + $scriptPath + '"') -PassThru
        try {
            $record = [ordered]@{
                schema = 'skeleton.windows-native-api-process.v1'; pid = $foreign.Id; api_port = 8877
                started_utc = $foreign.StartTime.ToUniversalTime().ToString('o')
                python_path = $python; executable_path = $python; command_sha256 = ('0' * 64)
            }
            $record | ConvertTo-Json | Set-Content -LiteralPath $layout.PidFile -Encoding UTF8
            $original = Get-Content -LiteralPath $layout.PidFile -Raw
            Get-SkeletonApiProcess -Layout $layout | Should -BeNullOrEmpty
            { Stop-SkeletonApi -Layout $layout } | Should -Throw '*not stopped*'
            $foreign.Refresh()
            $foreign.HasExited | Should -BeFalse
            (Get-Content -LiteralPath $layout.PidFile -Raw) | Should -BeExactly $original
            { Start-SkeletonApi -Layout $layout -RepoRoot $TestDrive } | Should -Throw '*unverified process record*'
            (Get-Content -LiteralPath $layout.PidFile -Raw) | Should -BeExactly $original
        }
        finally { if (-not $foreign.HasExited) { $foreign.Kill(); $foreign.WaitForExit(10000) | Out-Null }; $foreign.Dispose() }
    }
    It 'rejects a changed process start identity before permitting reuse or stop' {
        InModuleScope SkeletonFirstInstall {
            $receipt = [pscustomobject]@{
                schema = 'skeleton.windows-native-api-process.v1'; pid = 731; api_port = 8877
                started_utc = '2026-12-02T01:00:00.0000000Z'; python_path = 'python'
                executable_path = 'python'; command_sha256 = ('0' * 64)
            }
            Mock Read-SkeletonApiProcessReceipt { $receipt }
            Mock Get-SkeletonConfig { [pscustomobject]@{ repo_root = 'known-repo' } }
            Mock Get-SkeletonVenvPython { 'python' }
            Mock Get-Process { [pscustomobject]@{ Id = 731; Handle = 1; StartTime = [DateTime]::UtcNow } }
            Mock Get-SkeletonNativeProcessIdentity {
                [pscustomobject]@{
                    schema = $receipt.schema; pid = $receipt.pid; started_utc = '2026-12-02T02:00:00.0000000Z'
                    python_path = $receipt.python_path; executable_path = $receipt.executable_path; command_sha256 = $receipt.command_sha256
                }
            }
            Get-SkeletonApiProcess -Layout ([pscustomobject]@{ PidFile = 'fixture' }) | Should -BeNullOrEmpty
        }
    }
    It 'accepts the exact observed receipt when JSON represents the PID as a 64-bit integer' {
        InModuleScope SkeletonFirstInstall {
            $started = ([DateTime]::Parse('2026-12-02T01:00:00Z')).ToUniversalTime()
            $receipt = [pscustomobject]@{
                schema = 'skeleton.windows-native-api-process.v1'; pid = [long]731; api_port = 8877
                started_utc = $started.ToString('o'); python_path = 'python'
                executable_path = 'python'; command_sha256 = ('0' * 64)
            }
            Mock Read-SkeletonApiProcessReceipt { $receipt }
            Mock Get-SkeletonConfig { [pscustomobject]@{ repo_root = 'known-repo' } }
            Mock Get-SkeletonVenvPython { 'python' }
            Mock Get-Process { [pscustomobject]@{ Id = 731; Handle = 1; StartTime = $started } }
            Mock Get-SkeletonNativeProcessIdentity { $receipt }
            $owned = Get-SkeletonApiProcess -Layout ([pscustomobject]@{ PidFile = 'fixture' })
            $owned | Should -Not -BeNullOrEmpty
            $owned.Id | Should -Be 731
        }
    }
}

Describe 'Guarded daily launcher' {
    BeforeAll {
        $script:GuardedLauncher = Join-Path (Split-Path -Parent $PSScriptRoot) 'guarded-app.ps1'
        $errors = $tokens = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($script:GuardedLauncher, [ref]$tokens, [ref]$errors)
        if ($errors) { throw 'Guarded daily launcher failed to parse' }
        # Exercise the deployed probe with controlled local CLI observations.
        # Loading just this function avoids starting Docker or a real browser.
        $probe = $ast.Find({
            param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-LocalDocker'
        }, $true)
        . ([scriptblock]::Create($probe.Extent.Text))
        function Invoke-DockerDiagnostic([string]$Arguments) {
            $script:Requests.Add($Arguments)
            if ($Arguments.StartsWith('context inspect')) { return $script:Endpoint }
            return 'linux'
        }
    }

    BeforeEach {
        $script:Requests = New-Object System.Collections.Generic.List[string]
    }

    It 'rejects non-local Docker metadata before querying a daemon' -TestCases @(
        @{ endpoint = 'tcp://remote:2375' }, @{ endpoint = 'npipe:////server/pipe/remote' },
        @{ endpoint = 'npipe:////./pipe/name --context remote' }, @{ endpoint = $null }
    ) {
        param($endpoint)
        $script:Endpoint = $endpoint
        { Test-LocalDocker } | Should -Throw '*local Docker Desktop Linux context*'
        $script:Requests.Count | Should -Be 1
    }

    It 'binds the Linux readiness request to the observed Docker Desktop pipe' {
        $script:Endpoint = 'npipe:////./pipe/dockerDesktopLinuxEngine'
        Test-LocalDocker | Should -BeTrue
        $script:Requests.Count | Should -Be 2
        $script:Requests[1] | Should -BeExactly '--host npipe:////./pipe/dockerDesktopLinuxEngine info --format "{{.OSType}}"'
    }

    It 'runs the status command with a system Python and no native .venv' {
        $root = Join-Path $TestDrive 'guarded installation'
        $scripts = Join-Path $root 'scripts'
        $windows = Join-Path $scripts 'windows'
        $bin = Join-Path $root 'Docker/Docker/resources/bin'
        New-Item -ItemType Directory -Path $windows, $bin -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path (Split-Path -Parent $script:GuardedLauncher) 'SkeletonFirstInstall.psm1') -Destination $windows
        New-Item -ItemType File -Path (Join-Path $bin 'docker.exe') | Out-Null
        @'
import json, sys
assert sys.flags.isolated and sys.flags.no_site
assert sys.argv[1] == 'status' and sys.argv[2] == '--repository'
assert sys.argv[4] == '--source-ref' and sys.argv[5] == 'a' * 40
assert sys.argv[6:] == ['--images-env', 'images env', '--build-receipt', 'build receipt', '--operator-root', 'operator root']
print(json.dumps({'schema':'skeleton.guarded-local-lifecycle.v1', 'action':'status', 'qualified':False, 'ready':False}))
'@ | Set-Content -LiteralPath (Join-Path $scripts 'manage_guarded_local.py') -Encoding ASCII
        $original = @($env:ProgramFiles, $env:LOCALAPPDATA, $env:PATH)
        try {
            $env:ProgramFiles = $env:LOCALAPPDATA = $root
            $result = & $script:GuardedLauncher -Action Status -RepoRoot $root -SourceRef ('a' * 40) -OperatorRoot 'operator root' -ImagesEnv 'images env' -BuildReceipt 'build receipt'
            $LASTEXITCODE | Should -Be 0
            ($result | ConvertFrom-Json).ready | Should -BeFalse
        } finally {
            $env:ProgramFiles, $env:LOCALAPPDATA, $env:PATH = $original
        }
    }
}
