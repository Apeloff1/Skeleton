#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }

BeforeAll {
    Import-Module (Join-Path (Join-Path $PSScriptRoot '..') 'SkeletonFirstInstall.psm1') -Force
    $script:AddedCimStub = -not (Get-Command Get-CimInstance -ErrorAction SilentlyContinue)
    if ($script:AddedCimStub) {
        # Linux PowerShell omits CIM; Windows observation tests still exercise
        # the production parser through explicitly mocked OS observations.
        function global:Get-CimInstance { param($ClassName, $Filter) throw 'A Windows observation mock is required.' }
    }
    function New-TestNativeProcess {
        param([int]$Number, [DateTime]$Started, [bool]$Acknowledges = $true)
        $process = [pscustomobject]@{ Id = $Number; Handle = 1; StartTime = $Started; HasExited = $false; Kills = 0; Acknowledges = $Acknowledges; Disposed = $false }
        $process | Add-Member ScriptMethod Refresh { }
        $process | Add-Member ScriptMethod Dispose { $this.Disposed = $true }
        $process | Add-Member ScriptMethod Kill { $this.Kills++; $this.HasExited = $true }
        $process | Add-Member ScriptMethod WaitForExit { param($timeout) return $this.Kills -gt 0 -and $this.Acknowledges }
        return $process
    }
    function New-TestNativeIdentity {
        param([int]$Number, [DateTime]$Started, [string]$PythonPath)
        return [pscustomobject]@{ schema = 'skeleton.windows-native-api-process.v1'; pid = $Number
            started_utc = $Started.ToUniversalTime().ToString('o'); python_path = $PythonPath
            executable_path = $PythonPath; command_sha256 = ('a' * 64) }
    }
}

AfterAll {
    if ($script:AddedCimStub) { Remove-Item Function:\Get-CimInstance }
}

Describe 'Exact Windows native command grammar' {
    It 'admits trailing ASCII whitespace but retains its raw digest: <tail>' -TestCases @(
        @{ tail = '' }, @{ tail = ' ' }, @{ tail = "`t  " }
    ) {
        param($tail)
        $started = [DateTime]::UtcNow
        $process = New-TestNativeProcess -Number 77 -Started $started
        $python = [IO.Path]::GetFullPath((Join-Path $TestDrive 'installed python.exe'))
        $command = '"' + $python + '" -m skeleton.app.windows_first_install serve' + $tail
        InModuleScope SkeletonFirstInstall -Parameters @{ process = $process; python = $python; command = $command } {
            param($process, $python, $command)
            $script:grammarProcess = $process; $script:grammarPython = $python; $script:grammarCommand = $command
            Mock Test-SkeletonIsWindows { $true }
            Mock Get-Process { $script:grammarProcess }
            Mock Get-CimInstance { [pscustomobject]@{ ExecutablePath = $script:grammarPython; CommandLine = $script:grammarCommand } }
            $identity = Get-SkeletonNativeProcessIdentity -ProcessId 77 -PythonPath $python
            $identity | Should -Not -BeNullOrEmpty
            $hasher = [Security.Cryptography.SHA256]::Create()
            try { $digest = ($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($command)) | ForEach-Object { $_.ToString('x2') }) -join '' }
            finally { $hasher.Dispose() }
            $identity.command_sha256 | Should -BeExactly $digest
        }
    }
    It 'rejects controls, Unicode whitespace and extra arguments: <scenario>' -TestCases @(
        @{ scenario = 'LF'; tail = "`n" }, @{ scenario = 'CR'; tail = "`r" }, @{ scenario = 'NUL'; tail = ([string][char]0) },
        @{ scenario = 'nonbreaking space'; tail = ([string][char]0xa0) }, @{ scenario = 'unrecognized flag'; tail = ' --foreign' }, @{ scenario = 'second command'; tail = '; calc.exe' }
    ) {
        param($tail)
        $process = New-TestNativeProcess -Number 77 -Started ([DateTime]::UtcNow)
        $python = [IO.Path]::GetFullPath((Join-Path $TestDrive 'python.exe'))
        InModuleScope SkeletonFirstInstall -Parameters @{ process = $process; python = $python; tail = $tail } {
            param($process, $python, $tail)
            $script:grammarProcess = $process; $script:grammarPython = $python
            $script:grammarCommand = '"' + $python + '" -m skeleton.app.windows_first_install serve' + $tail
            Mock Test-SkeletonIsWindows { $true }
            Mock Get-Process { $script:grammarProcess }
            Mock Get-CimInstance { [pscustomobject]@{ ExecutablePath = $script:grammarPython; CommandLine = $script:grammarCommand } }
            Get-SkeletonNativeProcessIdentity -ProcessId 77 -PythonPath $python | Should -BeNullOrEmpty
        }
    }
}

Describe 'Trusted OS console infrastructure classification' {
    BeforeEach {
        $started = [DateTime]::Parse('2026-12-02T16:00:00Z').ToUniversalTime()
        $launcher = New-TestNativeProcess -Number 77 -Started $started
        $console = New-TestNativeProcess -Number 66 -Started $started.AddMilliseconds(7)
        $systemHost = 'C:\Windows\System32\conhost.exe'
        $observation = [pscustomobject]@{ ProcessId = 66; ParentProcessId = 77; ExecutablePath = $systemHost; CommandLine = ('\??\' + $systemHost + ' 0x4') }
    }
    It 'observes the exact system host without granting termination authority' {
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; console = $console; observation = $observation; systemHost = $systemHost } {
            param($launcher, $console, $observation, $systemHost)
            $script:consoleFixture = $console; $script:consoleObservation = $observation; $script:systemHostFixture = $systemHost
            Mock Get-SkeletonSystemConsoleHostPath { $script:systemHostFixture }
            Mock Get-Process { $script:consoleFixture }
            Mock Get-CimInstance { $script:consoleObservation }
            Test-SkeletonInfrastructureConsoleChild -Observation $observation -Launcher $launcher | Should -BeTrue
            $console.Kills | Should -Be 0
            $console.Disposed | Should -BeTrue
        }
    }
    It 'rejects forged or stale console infrastructure: <scenario>' -TestCases @(
        @{ scenario = 'lookalike path' }, @{ scenario = 'extra arguments' }, @{ scenario = 'Unicode suffix' },
        @{ scenario = 'wrong parent' }, @{ scenario = 'older generation' }
    ) {
        param($scenario)
        switch ($scenario) {
            'lookalike path' { $observation.ExecutablePath = 'C:\Temp\conhost.exe' }
            'extra arguments' { $observation.CommandLine += ' --foreign' }
            'Unicode suffix' { $observation.CommandLine += [char]0xa0 }
            'wrong parent' { $observation.ParentProcessId = 999 }
            'older generation' { $console.StartTime = $launcher.StartTime.AddSeconds(-1) }
        }
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; console = $console; observation = $observation; systemHost = $systemHost } {
            param($launcher, $console, $observation, $systemHost)
            $script:consoleFixture = $console; $script:consoleObservation = $observation; $script:systemHostFixture = $systemHost
            Mock Get-SkeletonSystemConsoleHostPath { $script:systemHostFixture }
            Mock Get-Process { $script:consoleFixture }
            Mock Get-CimInstance { $script:consoleObservation }
            Test-SkeletonInfrastructureConsoleChild -Observation $observation -Launcher $launcher | Should -BeFalse
            $console.Kills | Should -Be 0
        }
    }
    It 'waits through console-only startup before admitting one exact runtime' {
        $runtime = New-TestNativeProcess -Number 88 -Started $started.AddMilliseconds(49)
        $launchIdentity = New-TestNativeIdentity -Number 77 -Started $launcher.StartTime -PythonPath 'installed-venv-python'
        $runtimeIdentity = New-TestNativeIdentity -Number 88 -Started $runtime.StartTime -PythonPath 'attested-base-python'
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; console = $console; runtime = $runtime; observation = $observation; systemHost = $systemHost; launchIdentity = $launchIdentity; runtimeIdentity = $runtimeIdentity } {
            param($launcher, $console, $runtime, $observation, $systemHost, $launchIdentity, $runtimeIdentity)
            $script:consoleFixture = $console; $script:runtimeFixture = $runtime; $script:consoleObservation = $observation
            $script:systemHostFixture = $systemHost; $script:runtimeIdentityFixture = $runtimeIdentity; $script:childSnapshots = 0
            Mock Get-SkeletonSystemConsoleHostPath { $script:systemHostFixture }
            Mock Get-Process { if ($Id -eq 66) { $script:consoleFixture } else { $script:runtimeFixture } }
            Mock Get-CimInstance {
                if ($Filter -eq 'ParentProcessId = 77') {
                    $script:childSnapshots++
                    if ($script:childSnapshots -eq 1) { $script:consoleObservation }
                    else { @($script:consoleObservation, [pscustomobject]@{ ProcessId = 88; ParentProcessId = 77 }) }
                }
                elseif ($Filter -eq 'ProcessId = 66') { $script:consoleObservation }
                else { [pscustomobject]@{ ProcessId = 88; ParentProcessId = 77 } }
            }
            Mock Get-SkeletonNativeProcessIdentity { $script:runtimeIdentityFixture }
            Mock Start-Sleep { }
            $child = Wait-SkeletonRedirectedApiChild -Launcher $launcher -LauncherIdentity $launchIdentity -BasePythonPath 'attested-base-python'
            $child.Process.Id | Should -Be 88
            $script:childSnapshots | Should -Be 2
            $console.Kills | Should -Be 0
        }
    }
    It 'does not ignore a forged console alongside the runtime' {
        $launchIdentity = New-TestNativeIdentity -Number 77 -Started $launcher.StartTime -PythonPath 'installed-venv-python'
        $observation.ExecutablePath = 'C:\Temp\conhost.exe'
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; observation = $observation; systemHost = $systemHost; launchIdentity = $launchIdentity } {
            param($launcher, $observation, $systemHost, $launchIdentity)
            $script:consoleObservation = $observation; $script:systemHostFixture = $systemHost
            Mock Get-SkeletonSystemConsoleHostPath { $script:systemHostFixture }
            Mock Get-CimInstance { @($script:consoleObservation, [pscustomobject]@{ ProcessId = 88; ParentProcessId = 77 }) }
            { Wait-SkeletonRedirectedApiChild -Launcher $launcher -LauncherIdentity $launchIdentity -BasePythonPath 'attested-base-python' } | Should -Throw '*ambiguous*'
        }
    }
}

Describe 'Venv redirector custody' {
    BeforeEach {
        $started = [DateTime]::Parse('2026-12-02T16:00:00Z').ToUniversalTime()
        $launcher = New-TestNativeProcess -Number 77 -Started $started
        $runtime = New-TestNativeProcess -Number 88 -Started $started.AddMilliseconds(49)
        $launchIdentity = New-TestNativeIdentity -Number 77 -Started $launcher.StartTime -PythonPath 'installed-venv-python'
        $runtimeIdentity = New-TestNativeIdentity -Number 88 -Started $runtime.StartTime -PythonPath 'attested-base-python'
        $receipt = [pscustomobject]@{ schema = 'skeleton.windows-native-api-process.v2'; api_port = 8877; pid = 88
            python_path = 'installed-venv-python'; launcher = $launchIdentity; runtime = $runtimeIdentity }
    }
    It 'binds exactly one direct child without selecting a listener' {
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; launchIdentity = $launchIdentity; runtimeIdentity = $runtimeIdentity } {
            param($launcher, $runtime, $launchIdentity, $runtimeIdentity)
            $script:runtimeFixture = $runtime; $script:runtimeIdentityFixture = $runtimeIdentity
            Mock Get-CimInstance { [pscustomobject]@{ ProcessId = 88; ParentProcessId = 77 } }
            Mock Get-Process { $script:runtimeFixture }
            Mock Get-SkeletonNativeProcessIdentity { $script:runtimeIdentityFixture }
            $observed = Wait-SkeletonRedirectedApiChild -Launcher $launcher -LauncherIdentity $launchIdentity -BasePythonPath 'attested-base-python'
            $observed.Process.Id | Should -Be 88
            $observed.Identity.command_sha256 | Should -BeExactly $runtimeIdentity.command_sha256
        }
    }
    It 'publishes pending then nested runtime custody with actual private receipt replacement' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'receipt-roundtrip')
        Initialize-SkeletonLayout -Layout $layout
        Write-SkeletonApiProcessReceipt -Layout $layout -Receipt ([pscustomobject]@{ schema = 'skeleton.windows-native-api-launch-pending.v1'; pid = 77; api_port = 8877 })
        Write-SkeletonApiProcessReceipt -Layout $layout -Receipt $receipt -Replace
        $observed = Read-SkeletonApiProcessReceipt -Layout $layout
        $observed.schema | Should -BeExactly 'skeleton.windows-native-api-process.v2'
        $observed.runtime.pid | Should -Be 88
        $observed.launcher.command_sha256 | Should -BeExactly $launchIdentity.command_sha256
        $observed.launcher.started_utc | Should -BeOfType ([string])
        $observed.runtime.started_utc | Should -BeOfType ([string])
        Test-SkeletonNativeIdentityEqual -Expected $launchIdentity -Observed $observed.launcher | Should -BeTrue
        Test-SkeletonNativeIdentityEqual -Expected $runtimeIdentity -Observed $observed.runtime | Should -BeTrue
        @(Get-ChildItem -LiteralPath $layout.Run -Filter '*.tmp-*').Count | Should -Be 0
    }
    It 'retains exact UTC generation strings on current and legacy JSON readers' -TestCases @(
        @{ nested = $true }, @{ nested = $false }
    ) {
        param($nested)
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive "dates-$nested")
        Initialize-SkeletonLayout -Layout $layout
        $launchIdentity.started_utc = '2026-12-02T16:00:00.0000000Z'
        $runtimeIdentity.started_utc = '2026-12-02T16:00:00.0123400Z'
        $runtimeIdentity.python_path = 'C:\' + [char]0xf8 + '\python.exe'
        $runtimeIdentity.executable_path = $runtimeIdentity.python_path
        $source = if ($nested) { $receipt } else { $runtimeIdentity }
        Write-SkeletonApiProcessReceipt -Layout $layout -Receipt $source
        $json = Get-Content -LiteralPath $layout.PidFile -Raw -Encoding UTF8
        $current = Read-SkeletonApiProcessReceipt -Layout $layout
        $legacy = ConvertFrom-SkeletonLegacyProcessReceipt -Json $json
        foreach ($parsed in @($current, $legacy)) {
            if ($nested) {
                Test-SkeletonNativeIdentityEqual -Expected $launchIdentity -Observed $parsed.launcher | Should -BeTrue
                $actual = $parsed.runtime
            } else { $actual = $parsed }
            $actual.started_utc | Should -BeOfType ([string])
            $actual.started_utc | Should -BeExactly '2026-12-02T16:00:00.0123400Z'
            Test-SkeletonNativeIdentityEqual -Expected $runtimeIdentity -Observed $actual | Should -BeTrue
            $actual.started_utc = '2026-12-02T16:00:00.0123401Z'
            Test-SkeletonNativeIdentityEqual -Expected $runtimeIdentity -Observed $actual | Should -BeFalse
        }
        ('[' + $json + ']') | Set-Content -LiteralPath $layout.PidFile -Encoding UTF8
        Read-SkeletonApiProcessReceipt -Layout $layout | Should -BeNullOrEmpty
    }
    It 'rejects an ambiguous redirector child tree' {
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; launchIdentity = $launchIdentity } {
            param($launcher, $launchIdentity)
            Mock Get-CimInstance { @([pscustomobject]@{ ProcessId = 88 }, [pscustomobject]@{ ProcessId = 99 }) }
            { Wait-SkeletonRedirectedApiChild -Launcher $launcher -LauncherIdentity $launchIdentity -BasePythonPath 'attested-base-python' } | Should -Throw '*ambiguous*'
        }
    }
    It 'rejects a child with the wrong parent or creation order: <scenario>' -TestCases @(
        @{ scenario = 'wrong parent'; parent = 999; earlier = $false },
        @{ scenario = 'earlier generation'; parent = 77; earlier = $true }
    ) {
        param($scenario, $parent, $earlier)
        if ($earlier) { $runtime.StartTime = $launcher.StartTime.AddSeconds(-1); $runtimeIdentity.started_utc = $runtime.StartTime.ToString('o') }
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; launchIdentity = $launchIdentity; runtimeIdentity = $runtimeIdentity; parent = $parent } {
            param($launcher, $runtime, $launchIdentity, $runtimeIdentity, $parent)
            $script:runtimeFixture = $runtime; $script:runtimeIdentityFixture = $runtimeIdentity; $script:runtimeParent = $parent
            Mock Get-CimInstance { [pscustomobject]@{ ProcessId = 88; ParentProcessId = $script:runtimeParent } }
            Mock Get-Process { $script:runtimeFixture }
            Mock Get-SkeletonNativeProcessIdentity { $script:runtimeIdentityFixture }
            { Wait-SkeletonRedirectedApiChild -Launcher $launcher -LauncherIdentity $launchIdentity -BasePythonPath 'attested-base-python' } | Should -Throw '*did not match*'
        }
    }
    It 'verifies the start-issued runtime and avoids a reused launcher PID' {
        $launcher.StartTime = $launcher.StartTime.AddMinutes(1)
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; receipt = $receipt } {
            param($launcher, $runtime, $receipt)
            $script:launcherFixture = $launcher; $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt
            Mock Get-SkeletonConfig { [pscustomobject]@{ repo_root = 'installed-repo' } }
            Mock Get-SkeletonVenvPython { 'installed-venv-python' }
            Mock Get-SkeletonBasePythonPath { 'attested-base-python' }
            Mock Get-Process { if ($Id -eq 88) { $script:runtimeFixture } else { $script:launcherFixture } }
            Mock Get-SkeletonNativeProcessIdentity { $script:v2Receipt.runtime }
            Mock Get-CimInstance { [pscustomobject]@{ ParentProcessId = 77 } }
            $verified = Get-SkeletonV2ApiProcess -Layout ([pscustomobject]@{}) -Receipt $receipt
            $verified.Id | Should -Be 88
            $verified.SkeletonLauncherProcess | Should -BeNullOrEmpty
            $launcher.Kills | Should -Be 0
        }
    }
    It 'revalidates the runtime with its original launcher present=<present>' -TestCases @(
        @{ present = $true }, @{ present = $false }
    ) {
        param($present)
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive "revalidate-$present")
        Initialize-SkeletonLayout -Layout $layout
        Write-SkeletonApiProcessReceipt -Layout $layout -Receipt $receipt
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; receipt = $receipt; present = $present; layout = $layout } {
            param($launcher, $runtime, $receipt, $present, $layout)
            $script:launcherFixture = $launcher; $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt; $script:launcherPresent = $present
            Mock Get-SkeletonConfig { [pscustomobject]@{ repo_root = 'installed-repo' } }
            Mock Get-SkeletonVenvPython { 'installed-venv-python' }
            Mock Get-SkeletonBasePythonPath { 'attested-base-python' }
            Mock Get-Process { if ($Id -eq 88) { $script:runtimeFixture } elseif ($script:launcherPresent) { $script:launcherFixture } }
            Mock Get-SkeletonNativeProcessIdentity { if ($ProcessId -eq 88) { $script:v2Receipt.runtime } else { $script:v2Receipt.launcher } }
            Mock Get-CimInstance { [pscustomobject]@{ ParentProcessId = 77 } }
            $verified = Get-SkeletonApiProcess -Layout $layout
            $verified.Id | Should -Be 88
            if ($present) { $verified.SkeletonLauncherProcess.Id | Should -Be 77 }
            else { $verified.SkeletonLauncherProcess | Should -BeNullOrEmpty }
            $verified.SkeletonProcessReceipt.pid | Should -Be 88
        }
    }
    It 'rejects array-valued receipt identity fields' {
        $receipt.schema = @('skeleton.windows-native-api-process.v2')
        Get-SkeletonV2ApiProcess -Layout ([pscustomobject]@{}) -Receipt $receipt | Should -BeNullOrEmpty
        $receipt.schema = 'skeleton.windows-native-api-process.v2'
        $receipt.python_path = @('installed-venv-python')
        Get-SkeletonV2ApiProcess -Layout ([pscustomobject]@{}) -Receipt $receipt | Should -BeNullOrEmpty
    }
    It 'explains an unavailable runtime without exposing the receipt or granting stop authority: <state>' -TestCases @(
        @{ state = 'exited'; reason = 'runtime has exited' }
        @{ state = 'reused'; reason = 'different process' }
        @{ state = 'live'; reason = 'process is live' }
    ) {
        param($state, $reason)
        if ($state -eq 'exited') { $runtime.HasExited = $true }
        if ($state -eq 'reused') { $runtime.StartTime = $runtime.StartTime.AddTicks(1) }
        $receipt.runtime.python_path = 'PRIVATE_VALUE'
        InModuleScope SkeletonFirstInstall -Parameters @{ runtime = $runtime; receipt = $receipt; reason = $reason } {
            param($runtime, $receipt, $reason)
            $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt
            Mock Read-SkeletonApiProcessReceipt { $script:v2Receipt }
            Mock Get-Process { $script:runtimeFixture }
            $message = Get-SkeletonApiIdentityFailure -Layout ([pscustomobject]@{})
            $message | Should -Match $reason
            $message | Should -Not -Match 'PRIVATE_VALUE'
            $runtime.Kills | Should -Be 0
            $runtime.Disposed | Should -BeTrue
        }
    }
    It 'recognizes a missing process after the launching shell has exited' {
        $layout = Get-SkeletonLayout -DataRoot (Join-Path $TestDrive 'missing-process')
        Initialize-SkeletonLayout -Layout $layout
        $receipt.runtime.pid = [int]::MaxValue
        $receipt.pid = $receipt.runtime.pid
        Write-SkeletonApiProcessReceipt -Layout $layout -Receipt $receipt
        Get-SkeletonApiIdentityFailure -Layout $layout | Should -Match 'runtime could not be found'
        Test-Path -LiteralPath $layout.PidFile | Should -BeTrue
    }
    It 'rejects changed runtime identity and extra receipt fields' {
        $receipt | Add-Member -NotePropertyName unexpected -NotePropertyValue $true
        Get-SkeletonV2ApiProcess -Layout ([pscustomobject]@{}) -Receipt $receipt | Should -BeNullOrEmpty
        $receipt.PSObject.Properties.Remove('unexpected')
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; receipt = $receipt } {
            param($launcher, $runtime, $receipt)
            $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt
            Mock Get-SkeletonConfig { [pscustomobject]@{ repo_root = 'installed-repo' } }
            Mock Get-SkeletonVenvPython { 'installed-venv-python' }
            Mock Get-SkeletonBasePythonPath { 'attested-base-python' }
            Mock Get-Process { $script:runtimeFixture }
            Mock Get-SkeletonNativeProcessIdentity { $wrong = $script:v2Receipt.runtime | Select-Object *; $wrong.command_sha256 = ('b' * 64); $wrong }
            Get-SkeletonV2ApiProcess -Layout ([pscustomobject]@{}) -Receipt $receipt | Should -BeNullOrEmpty
        }
    }
    It 'stops the actual child before its retained launcher and requires both exit acknowledgements' {
        $runtime | Add-Member -NotePropertyName SkeletonLauncherProcess -NotePropertyValue $launcher
        $runtime | Add-Member -NotePropertyName SkeletonProcessReceipt -NotePropertyValue $receipt
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; receipt = $receipt } {
            param($launcher, $runtime, $receipt)
            $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt
            Mock Get-SkeletonApiProcess { $script:runtimeFixture }
            Mock Read-SkeletonApiProcessReceipt { $script:v2Receipt }
            Mock Wait-SkeletonApiPortClosed { $script:runtimeFixture.Kills -eq 1 -and $script:runtimeFixture.SkeletonLauncherProcess.Kills -eq 1 }
            Mock Test-Path { $true }
            Mock Remove-Item { }
            Stop-SkeletonApi -Layout ([pscustomobject]@{ PidFile = 'private-receipt' }) | Should -BeTrue
            $runtime.Kills | Should -Be 1
            $launcher.Kills | Should -Be 1
            Should -Invoke Remove-Item -Times 1
            Should -Invoke Wait-SkeletonApiPortClosed -Times 1 -ParameterFilter { $Port -eq 8877 }
        }
    }
    It 'retains custody and never kills the launcher when runtime exit is unacknowledged' {
        $runtime.Acknowledges = $false
        $runtime | Add-Member -NotePropertyName SkeletonLauncherProcess -NotePropertyValue $launcher
        $runtime | Add-Member -NotePropertyName SkeletonProcessReceipt -NotePropertyValue $receipt
        InModuleScope SkeletonFirstInstall -Parameters @{ launcher = $launcher; runtime = $runtime; receipt = $receipt } {
            param($launcher, $runtime, $receipt)
            $script:runtimeFixture = $runtime; $script:v2Receipt = $receipt
            Mock Get-SkeletonApiProcess { $script:runtimeFixture }
            Mock Read-SkeletonApiProcessReceipt { $script:v2Receipt }
            Mock Remove-Item { }
            { Stop-SkeletonApi -Layout ([pscustomobject]@{ PidFile = 'private-receipt' }) } | Should -Throw '*not acknowledged exit*'
            $launcher.Kills | Should -Be 0
            Should -Invoke Remove-Item -Times 0
        }
    }
    It 'does not archive stale custody while the recorded API port remains open' {
        InModuleScope SkeletonFirstInstall -Parameters @{ receipt = $receipt } {
            param($receipt)
            $script:v2Receipt = $receipt
            Mock Get-SkeletonApiProcess { $null }
            Mock Read-SkeletonApiProcessReceipt { $script:v2Receipt }
            Mock Test-Path { $true }
            Mock Get-Process { $null }
            Mock Wait-SkeletonApiPortClosed { $false }
            Mock Move-Item { }
            Mock Start-Process { }
            { Start-SkeletonApi -RepoRoot 'installed-repo' -Layout ([pscustomobject]@{ PidFile = 'private-receipt' }) } | Should -Throw '*recorded port remains open*'
            Should -Invoke Move-Item -Times 0
            Should -Invoke Start-Process -Times 0
        }
    }
    It 'retains pending custody even after a lost launcher and temporarily closed port' {
        $pending = [pscustomobject]@{ schema = 'skeleton.windows-native-api-launch-pending.v1'; pid = 77; api_port = 8877 }
        InModuleScope SkeletonFirstInstall -Parameters @{ pending = $pending } {
            param($pending)
            $script:pendingFixture = $pending
            Mock Get-SkeletonApiProcess { $null }
            Mock Read-SkeletonApiProcessReceipt { $script:pendingFixture }
            Mock Test-Path { $true }
            Mock Get-Process { $null }
            Mock Wait-SkeletonApiPortClosed { $true }
            Mock Remove-Item { }
            Mock Move-Item { }
            { Start-SkeletonApi -RepoRoot 'installed-repo' -Layout ([pscustomobject]@{ PidFile = 'pending-receipt' }) } | Should -Throw '*pending receipt was retained*'
            { Stop-SkeletonApi -Layout ([pscustomobject]@{ PidFile = 'pending-receipt' }) } | Should -Throw '*pending receipt was retained*'
            Should -Invoke Remove-Item -Times 0
            Should -Invoke Move-Item -Times 0
            Should -Invoke Wait-SkeletonApiPortClosed -Times 0
        }
    }
}

Describe 'Canonical native liveness' {
    It 'accepts actual liveness without claiming readiness' {
        $json = '{"alive":true,"application":{"name":"Skeleton","version":"16.0.0","component":"engine","ingress_prefix":"/api/v1"},"ready":false}'
        Test-SkeletonApiLiveness -Response ([pscustomobject]@{ StatusCode = 200; Content = $json }) | Should -BeTrue
    }
    It 'rejects malformed, spoofed and non-scalar canonical liveness: <json>' -TestCases @(
        @{ json = '{"status":"up","probes":[]}' }, @{ json = 'null' }, @{ json = '[]' }, @{ json = '{bad' },
        @{ json = '{"alive":"true","application":{}}' },
        @{ json = '{"alive":false,"application":{}}' },
        @{ json = '{"alive":1,"application":{}}' },
        @{ json = '{"alive":true,"application":{"name":["Skeleton"],"version":"16","component":"engine","ingress_prefix":"/api/v1"}}' },
        @{ json = '{"alive":true,"application":{"name":"Other","version":"16","component":"engine","ingress_prefix":"/api/v1"}}' },
        @{ json = '{"alive":true,"application":{"name":"Skeleton","version":"","component":"engine","ingress_prefix":"/api/v1"}}' },
        @{ json = '{"alive":true,"application":{"name":"Skeleton","version":16,"component":"engine","ingress_prefix":"/api/v1"}}' },
        @{ json = '{"alive":true,"application":{"name":"Skeleton","version":"16","component":"backend","ingress_prefix":"/api/v1"}}' },
        @{ json = '{"alive":true,"application":{"name":"Skeleton","version":"16","component":"engine","ingress_prefix":"/api"}}' }
    ) {
        param($json)
        Test-SkeletonApiLiveness -Response ([pscustomobject]@{ StatusCode = 200; Content = $json }) | Should -BeFalse
    }
    It 'rejects HTTP errors and oversized liveness bodies' {
        Test-SkeletonApiLiveness -Response ([pscustomobject]@{ StatusCode = 401; Content = '{}' }) | Should -BeFalse
        Test-SkeletonApiLiveness -Response ([pscustomobject]@{ StatusCode = 302; Content = '{}' }) | Should -BeFalse
        Test-SkeletonApiLiveness -Response ([pscustomobject]@{ StatusCode = 200; Content = ('x' * 65537) }) | Should -BeFalse
    }
}

Describe 'Bounded native port refusal observation' {
    It 'shares one remaining deadline across unknown connection results' {
        InModuleScope SkeletonFirstInstall {
            $script:portProbeBudgets = New-Object System.Collections.Generic.List[int]
            Mock Test-SkeletonApiPortClosed {
                $script:portProbeBudgets.Add($TimeoutMilliseconds)
                return $false
            }
            Mock Start-Sleep { }
            Wait-SkeletonApiPortClosed -Port 8877 -TimeoutMilliseconds 50 | Should -BeFalse
            $script:portProbeBudgets.Count | Should -BeGreaterThan 0
            foreach ($budget in $script:portProbeBudgets) {
                $budget | Should -BeGreaterOrEqual 1
                $budget | Should -BeLessOrEqual 50
            }
            for ($index = 1; $index -lt $script:portProbeBudgets.Count; $index++) {
                $script:portProbeBudgets[$index] | Should -BeLessOrEqual $script:portProbeBudgets[$index - 1]
            }
        }
    }
}

Describe 'Physical Windows venv API roundtrip' {
    It 'starts, observes, stops and restarts the actual installed redirector runtime' {
        if (-not (Test-SkeletonIsWindows)) { Set-ItResult -Skipped -Because 'Actual Windows process custody is required'; return }
        $repo = (Resolve-Path -LiteralPath (Join-Path (Join-Path (Join-Path $PSScriptRoot '..') '..') '..')).Path
        if (-not (Test-Path -LiteralPath (Get-SkeletonVenvPython -RepoRoot $repo))) {
            Set-ItResult -Skipped -Because 'The actual installed virtual environment is required'; return
        }
        $root = Join-Path (Join-Path $env:LOCALAPPDATA 'Skeleton\qa') ('native-roundtrip-' + [guid]::NewGuid().ToString('n'))
        $layout = Get-SkeletonLayout -DataRoot $root
        Initialize-SkeletonLayout -Layout $layout
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        try { $port = $listener.LocalEndpoint.Port }
        finally { $listener.Stop() }
        Set-SkeletonConfig -Layout $layout -RepoRoot $repo -Provider none -Port $port | Out-Null
        $clean = $false
        $primaryFailure = $null
        try {
            $first = Start-SkeletonApi -RepoRoot $repo -Layout $layout
            Wait-SkeletonApi -Port $port -TimeoutSeconds 30 | Should -BeTrue
            $receipt = Read-SkeletonApiProcessReceipt -Layout $layout
            $receipt.schema | Should -BeExactly 'skeleton.windows-native-api-process.v2'
            $first.Id | Should -Be $receipt.runtime.pid
            $first.Id | Should -Not -Be $receipt.launcher.pid
            (Get-SkeletonApiProcess -Layout $layout).Id | Should -Be $first.Id
            Stop-SkeletonApi -Layout $layout | Should -BeTrue
            $first.WaitForExit(1000) | Should -BeTrue
            Test-SkeletonApiPortClosed -Port $port | Should -BeTrue
            Test-Path -LiteralPath $layout.PidFile | Should -BeFalse
            # Model a host which captures stdout and stderr and waits for EOF
            # before moving to the next step. A background API inheriting these
            # handles keeps its launcher's pipes open until the host kills it.
            $shell = [Diagnostics.Process]::new()
            try {
                $shell.StartInfo.FileName = if ($PSVersionTable.PSEdition -eq 'Core') {
                    Join-Path $PSHOME 'pwsh.exe'
                } else { Join-Path $PSHOME 'powershell.exe' }
                $launcher = Join-Path $repo 'scripts\windows\skeleton.ps1'
                $shell.StartInfo.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $launcher + '" start -DataRoot "' + $root + '"'
                $shell.StartInfo.UseShellExecute = $false
                $shell.StartInfo.RedirectStandardOutput = $true
                $shell.StartInfo.RedirectStandardError = $true
                $shell.Start() | Should -BeTrue
                $stdout = $shell.StandardOutput.ReadToEndAsync()
                $stderr = $shell.StandardError.ReadToEndAsync()
                $shell.WaitForExit(150000) | Should -BeTrue
                $shell.ExitCode | Should -Be 0
                $stdout.Wait(3000) | Should -BeTrue -Because 'the API must not retain shell stdout'
                $stderr.Wait(3000) | Should -BeTrue -Because 'the API must not retain shell stderr'
            }
            finally { $shell.Dispose() }
            $second = Get-SkeletonApiProcess -Layout $layout
            $second | Should -Not -BeNullOrEmpty
            Wait-SkeletonApi -Port $port -TimeoutSeconds 30 | Should -BeTrue
            $second.StartTime.ToUniversalTime().ToString('o') | Should -Not -Be $receipt.runtime.started_utc
            Stop-SkeletonApi -Layout $layout | Should -BeTrue
            $second.WaitForExit(1000) | Should -BeTrue
            Test-SkeletonApiPortClosed -Port $port | Should -BeTrue
            $clean = $true
        }
        catch { $primaryFailure = $_; throw }
        finally {
            try {
                if (Test-Path -LiteralPath $layout.PidFile) {
                    Stop-SkeletonApi -Layout $layout | Out-Null
                    $clean = Test-SkeletonApiPortClosed -Port $port
                }
            }
            catch {
                $clean = $false
                if (-not $primaryFailure) { throw }
                Write-Warning ('Qualification cleanup held: ' + $_.Exception.Message)
            }
            if ($clean) { Remove-Item -LiteralPath $root -Recurse -Force }
            else { Write-Warning "Private Windows qualification custody retained at $root; inspect its process receipt before cleanup." }
        }
    }
}
