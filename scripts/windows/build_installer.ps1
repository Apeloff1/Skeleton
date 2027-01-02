param(
    [string]$Version = "",
    [string]$SourceRef = "HEAD"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$BuildRoot = Join-Path $RepoRoot ".build\windows-installer"
$OutputDir = Join-Path $RepoRoot "dist\windows"
$StagedOutputDir = Join-Path $BuildRoot "output"
$ShortDrive = "W:"
# Do not use Join-Path against the virtual drive until SUBST has created it.
# PowerShell validates PSDrive existence during Join-Path resolution.
$PayloadDir = "$ShortDrive\payload"
$LauncherDist = "$ShortDrive\launcher-dist"
$LauncherWork = "$ShortDrive\launcher-work"
$LauncherSpec = "$ShortDrive\launcher-spec"
$ArchivePath = "$ShortDrive\source.zip"
# The compiled entrypoints and installer recipe must come from the archived
# SourceRef, not potentially divergent files in the working checkout.

# SourceRef may point to a different revision than the working checkout.
# Validate it even when -Version is explicit, before touching build output.
$SourceCommit = & git -C $RepoRoot rev-parse --verify --end-of-options "$($SourceRef)^{commit}"
if ($LASTEXITCODE -ne 0 -or $SourceCommit -notmatch '^[0-9a-f]{40,64}$') {
    throw "Unable to resolve SourceRef to a commit: $SourceRef"
}
$PyProjectLines = & git -C $RepoRoot show "$($SourceCommit):pyproject.toml"
if ($LASTEXITCODE -ne 0) {
    throw "Unable to load pyproject.toml from SourceRef $SourceRef"
}
$PyProject = $PyProjectLines -join "`n"
if ($PyProject -notmatch '(?ms)^\[project\].*?^version\s*=\s*"([^"]+)"') {
    throw "Unable to resolve [project].version from pyproject.toml"
}
$SourceVersion = $Matches[1]
if (-not $Version) {
    $Version = $SourceVersion
} elseif ($Version -ne $SourceVersion) {
    throw "Installer version does not match archived SourceRef: $Version versus $SourceVersion"
}

if ($Version -notmatch '^(?<numeric>\d+\.\d+\.\d+)(?:[.+-][0-9A-Za-z][0-9A-Za-z.+-]*)?$') {
    throw "Installer version must use a filename-safe numeric major.minor.patch version: $Version"
}

$NumericVersion = $Matches.numeric
$VersionInfoVersion = "$NumericVersion.0"
$PublishedInstaller = Join-Path $OutputDir "Skeleton-Setup-$Version-windows-x64.exe"
$PublishedHash = "$PublishedInstaller.sha256"
if ((Test-Path -LiteralPath $PublishedInstaller) -or (Test-Path -LiteralPath $PublishedHash)) {
    throw "Installer output already exists for version $Version. Move or archive both files explicitly before rebuilding."
}

if (Test-Path $ShortDrive) {
    throw "Temporary build drive $ShortDrive is already in use"
}
if (Test-Path -LiteralPath $BuildRoot) {
    Remove-Item -LiteralPath $BuildRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $BuildRoot, $StagedOutputDir | Out-Null
& subst $ShortDrive $BuildRoot
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $ShortDrive)) {
    throw "Unable to create short Windows build drive $ShortDrive"
}
# Only clean up a drive mapping after the successful SUBST above. A global
# trap can also catch failures before SUBST (including a user-owned W: drive).
try {
New-Item -ItemType Directory -Force -Path $PayloadDir, $LauncherDist, $LauncherWork, $LauncherSpec | Out-Null

Write-Host "==> Staging curated application payload from $SourceRef via $ShortDrive"
# Read the assembly contract from the exact archived ref. All declared required
# paths must be carried into the installable payload, not just the five services.
$SourceManifestText = & git -C $RepoRoot show "$($SourceCommit):skeleton/app/manifest.json"
if ($LASTEXITCODE -ne 0) {
    throw "Unable to load application assembly manifest from SourceRef $SourceRef"
}
$SourceManifest = ($SourceManifestText -join "`n") | ConvertFrom-Json
if (-not $SourceManifest.required_paths) {
    throw "Archived application manifest has no required_paths"
}
$RuntimePaths = @(
    ".dockerignore",
    "Dockerfile.dockerignore",
    "Dockerfile.guarded",
    "Dockerfile.guarded.dockerignore",
    ".env.example",
    "Dockerfile",
    "README.md",
    "docker-compose.yml",
    "docker-compose.hot.yml",
    "docker-compose.guarded.yml",
    "pyproject.toml",
    "requirements.txt",
    "backend",
    "frontend",
    "skeleton",
    "scripts",
    "packaging",
    # The governance/build configuration is consumed by several application
    # subsystems after installation, not just at Docker image build time.
    # This source tree contains no paths over the portable 190-char budget.
    "machine",
    # The installed launcher runs the same assembly preflight as the checkout.
    # Include every otherwise-unbundled manifest requirement and every root/
    # backend Dockerfile COPY input. Missing inputs make the first install fail
    # before Docker can build the services.
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".github/copilot-instructions.md",
    ".cursor/rules/architecture.mdc",
    "docs/ARCHITECTURE_MAP.md",
    "docs/AI_APP_CONSTRUCTION_MANUAL.md",
    # Lifecycle refusals must point to recovery guidance in the installed payload.
    "docs/APP_ASSEMBLY.md",
    "docs/GAME_CREATOR_CLI.md",
    # Installed guarded-role commands must retain their exact public guide.
    "docs/install",
    "docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md",
    "docs/ai/LOCAL_CODING_PROFILE.md",
    "machine/manifest.json",
    "machine/architecture.json",
    "machine/ai_app_construction.json",
    "machine/capability_interfaces.json",
    "machine/state_topology.json",
    "machine/ai_capabilities.json",
    "machine/ai_runtime_schemas.json",
    "machine/ai_implementation_handoff.json",
    "machine/ai_closure_evidence.json",
    "machine/enterprise_ai_superiority.json",
    "machine/enterprise_ai_implementation_notes_index.json",
    # Historical MasterMap progression snapshots are repository evidence, not
    # runtime inputs. Some intentionally verbose names breach Win32's legacy
    # destination-path boundary when installed under a normal user profile.
    ":(exclude)backend/gameforge/jeeves/jeeves_mastermap_*.json",
    ":(exclude)skeleton/ai/research/legacy/gameforge/jeeves/jeeves_mastermap_*.json"
) + @($SourceManifest.required_paths)
$RuntimePaths = @($RuntimePaths | Select-Object -Unique)
$ArchiveArgs = @(
    "-C", $RepoRoot,
    "archive",
    "--format=zip",
    "--output=$ArchivePath",
    $SourceCommit,
    "--"
) + $RuntimePaths
& git @ArchiveArgs
if ($LASTEXITCODE -ne 0) {
    throw "git archive failed"
}

# Inspect ZIP metadata before Expand-Archive touches NTFS. Linux-valid Git
# paths can collide on Windows, use reserved names, or exceed the installer's
# portable path budget; rejecting them after extraction is too late.
# The ZIP admission policy is part of the archived source contract. Never
# validate one revision's payload with a different working-tree script.
# Materialize the exact committed checker outside the untrusted ZIP before
# extracting any archive member.
$ArchivePreflight = Join-Path $BuildRoot "check_payload_zip.py"
$ArchivePreflightText = & git -C $RepoRoot show "$($SourceCommit):scripts/windows/check_payload_zip.py"
if ($LASTEXITCODE -ne 0 -or -not $ArchivePreflightText) {
    throw "Archived SourceRef has no Windows payload ZIP preflight checker"
}
[IO.File]::WriteAllText(
    $ArchivePreflight,
    (($ArchivePreflightText -join "`n") + "`n"),
    [Text.UTF8Encoding]::new($false)
)
if (-not (Test-Path -LiteralPath $ArchivePreflight -PathType Leaf)) {
    throw "Unable to stage SourceRef ZIP preflight checker"
}
$DefaultInstallRoot = "C:\Users\" + ("x" * 32) + "\AppData\Local\Programs\Skeleton"
& python $ArchivePreflight --archive $ArchivePath --install-root $DefaultInstallRoot
if ($LASTEXITCODE -ne 0) {
    throw "Windows payload ZIP preflight rejected the archived SourceRef"
}
Expand-Archive -LiteralPath $ArchivePath -DestinationPath $PayloadDir -Force

foreach ($RequiredPath in $SourceManifest.required_paths) {
    $StagedPath = Join-Path $PayloadDir $RequiredPath
    if (-not (Test-Path -LiteralPath $StagedPath -PathType Leaf)) {
        throw "Windows payload missing required assembly path: $RequiredPath"
    }
}

$EntryPoint = Join-Path $PayloadDir "packaging\windows\launcher_entry.py"
$ConsoleEntryPoint = Join-Path $PayloadDir "packaging\windows\offline_cli_entry.py"
$InstallerScript = Join-Path $PayloadDir "packaging\windows\SkeletonSetup.iss"
foreach ($RequiredSource in @($EntryPoint, $ConsoleEntryPoint, $InstallerScript)) {
    if (-not (Test-Path -LiteralPath $RequiredSource -PathType Leaf)) {
        throw "Staged installer source missing: $RequiredSource"
    }
}
$StagedPyProject = Get-Content -Raw -LiteralPath (Join-Path $PayloadDir "pyproject.toml")
if ($StagedPyProject -notmatch '(?ms)^\[project\].*?^version\s*=\s*"([^"]+)"') {
    throw "Staged pyproject.toml has no project version"
}
if ($Matches[1] -ne $Version) {
    throw "Installer version does not match archived SourceRef: $Version versus $($Matches[1])"
}
Write-Host "Archived source version verified: $Version"

# Fail before PyInstaller/Inno Setup if the packaged checkout cannot pass the
# very same file preflight that Skeleton.exe uses on first launch.
$PayloadManifestPath = Join-Path $PayloadDir "skeleton\app\manifest.json"
if (-not (Test-Path -LiteralPath $PayloadManifestPath)) {
    throw "Staged application manifest is missing: $PayloadManifestPath"
}
$PayloadManifest = Get-Content -Raw -LiteralPath $PayloadManifestPath | ConvertFrom-Json
$RequiredPayloadPaths = @($PayloadManifest.required_paths)
# Docker COPY inputs are not all named in the assembly manifest. Validate the
# root and backend Dockerfiles' explicit machine/docs inputs as well.
foreach ($Dockerfile in @("Dockerfile", "backend\Dockerfile")) {
    $DockerPath = Join-Path $PayloadDir $Dockerfile
    if (-not (Test-Path -LiteralPath $DockerPath)) {
        throw "Staged Dockerfile is missing: $Dockerfile"
    }
    foreach ($Line in (Get-Content -LiteralPath $DockerPath)) {
        if ($Line -match '^\s*COPY\s+.*?\s((?:machine|docs)/[^\s]+)\s') {
            $RequiredPayloadPaths += $Matches[1]
        }
    }
}
$MissingPayloadPaths = @(
    $RequiredPayloadPaths | Sort-Object -Unique | Where-Object {
        -not (Test-Path -LiteralPath (Join-Path $PayloadDir $_))
    }
)
if ($MissingPayloadPaths.Count -gt 0) {
    throw ("Windows payload lacks required app/Docker inputs: " + ($MissingPayloadPaths -join ", "))
}

# Keep the installed runtime portable across ordinary Windows user-profile
# paths. This is checked before compilation so path regressions fail cheaply
# and with the exact offending relative path.
$MaxRuntimeRelativePathChars = 190
$MaxRuntimeDefaultInstallChars = 240
$PathBudgetViolations = @(
    Get-ChildItem -LiteralPath $PayloadDir -File -Recurse | ForEach-Object {
        $relative = [IO.Path]::GetRelativePath($PayloadDir, $_.FullName)
        $portable = $relative.Replace("\", "/")
        $absolute = Join-Path $DefaultInstallRoot $relative
        $relativeUtf8Bytes = [Text.Encoding]::UTF8.GetByteCount($portable)
        $absoluteUtf8Bytes = [Text.Encoding]::UTF8.GetByteCount($absolute)
        if ($relative.Length -gt $MaxRuntimeRelativePathChars -or
            $relativeUtf8Bytes -gt $MaxRuntimeRelativePathChars -or
            $absolute.Length -gt $MaxRuntimeDefaultInstallChars -or
            $absoluteUtf8Bytes -gt $MaxRuntimeDefaultInstallChars) {
            [PSCustomObject]@{
                Utf8Bytes = $relativeUtf8Bytes
                Utf16Units = $relative.Length
                InstalledUtf8Bytes = $absoluteUtf8Bytes
                InstalledUtf16Units = $absolute.Length
                Path = $portable
            }
        }
    }
)
if ($PathBudgetViolations.Count -gt 0) {
    Write-Host "Windows runtime payload path budget exceeded:"
    $PathBudgetViolations |
        Sort-Object InstalledUtf16Units -Descending |
        Format-Table -AutoSize |
        Out-String |
        Write-Host
    throw "Runtime payload exceeds relative ($MaxRuntimeRelativePathChars) or installed ($MaxRuntimeDefaultInstallChars) path budget"
}

Write-Host "==> Building standalone Skeleton.exe"
$NativeDependencies = Join-Path $PayloadDir "packaging\windows\native-constraints.txt"
& python -m pip install --disable-pip-version-check --no-input --requirement $NativeDependencies "pyinstaller==6.22.3" "pydantic[email]>=2.14.4,<3"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller/runtime dependency installation failed"
}

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--name", "Skeleton",
    "--distpath", $LauncherDist,
    "--workpath", $LauncherWork,
    "--specpath", $LauncherSpec,
    "--paths", $PayloadDir,
    "--additional-hooks-dir", (Join-Path $PayloadDir "packaging\windows\hooks"),
    "--collect-data", "skeleton.app",
    "--collect-data", "skeleton.ai.game_builder",
    "--hidden-import", "skeleton.app.creator_desktop",
    # Jeeves save support resolves its snapshot serializers via import_module.
    "--hidden-import", "skeleton.persistence.snapshots",
    "--collect-data", "skeleton.forge",
    "--hidden-import", "skeleton.forge.expedition_profiles",
    "--collect-data", "skeleton.audio.eras.caps",
    "--collect-submodules", "skeleton.audio.eras.caps",
    "--collect-data", "skeleton.cue.gb46.caps",
    "--collect-submodules", "skeleton.cue.gb46.caps",
    "--hidden-import", "skeleton.app.health",
    "--hidden-import", "skeleton.app.installer",
    "--hidden-import", "skeleton.app.preloader",
    "--hidden-import", "skeleton.app.setup_runtime",
    "--hidden-import", "skeleton.app.local_ai",
    "--hidden-import", "skeleton.app.local_ai_acceptance",
    "--hidden-import", "skeleton.app.local_ai_benchmark",
    "--hidden-import", "skeleton.app.local_ai_dataset",
    "--hidden-import", "skeleton.app.local_ai_gguf",
    "--hidden-import", "skeleton.app.local_ai_improvement",
    "--hidden-import", "skeleton.app.local_ai_replay",
    "--hidden-import", "skeleton.app.local_ai_training",
    "--hidden-import", "skeleton.app.local_ai_transcript",
    "--hidden-import", "skeleton.app.offline_chat_cli",
    "--hidden-import", "skeleton.app.offline_cli",
    "--hidden-import", "skeleton.app.offline_qualification",
    "--hidden-import", "skeleton.app.offline_snapshot",
    "--hidden-import", "skeleton.app.offline_library",
    "--hidden-import", "skeleton.app.offline_workspace",
    "--hidden-import", "skeleton.app.offline_audit",
    "--hidden-import", "skeleton.app.offline_readiness",
    "--hidden-import", "skeleton.ai.training.jeeves_multidomain",
    "--hidden-import", "skeleton.ai.training.jeeves_parallel_mirrors",
    "--hidden-import", "skeleton.ai.training.jeeves_capacity_growth",
    "--hidden-import", "skeleton.ai.training.jeeves_capability_replay",
    "--hidden-import", "skeleton.ai.training.jeeves_cinematic_simulation",
    "--hidden-import", "skeleton.ai.training.jeeves_adaptive_sim_training",
    "--hidden-import", "skeleton.ai.training.jeeves_boomerang_queue",
    "--hidden-import", "skeleton.app.offline_index_queue",
    "--hidden-import", "skeleton.app.offline_http",
    "--hidden-import", "skeleton.app.offline_knowledge",
    "--hidden-import", "skeleton.app.offline_grounding",
    "--hidden-import", "skeleton.app.offline_web",
    "--hidden-import", "skeleton.ai.runtime.inference.local",
    "--hidden-import", "skeleton.ai.runtime.inference.native_runtime",
    "--hidden-import", "skeleton.ai.runtime.inference.artifact",
    "--hidden-import", "skeleton.ai.runtime.inference.deployment",
    "--hidden-import", "skeleton.ai.runtime.inference.llama_cpp",
    "--hidden-import", "skeleton.ai.model_runtime.native_llm_runtime",
    "--hidden-import", "skeleton.ai.model_runtime.offline_chat",
    "--hidden-import", "skeleton.ai.model_runtime.chat_engine",
    "--hidden-import", "skeleton.ai.model_runtime.chat_protocol",
    "--hidden-import", "skeleton.ai.model_runtime.runtime_checkpoint",
    "--hidden-import", "skeleton.ai.model_runtime.tokenization",
    "--hidden-import", "skeleton.cortex.transformer",
    "--hidden-import", "tkinter",
    $EntryPoint
)
# Force both freezes to resolve first-party modules from the staged revision.
$PreviousPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = $PayloadDir
Push-Location -LiteralPath $PayloadDir
try {
& python @PyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller launcher build failed"
}

$LauncherExe = Join-Path $LauncherDist "Skeleton.exe"
if (-not (Test-Path -LiteralPath $LauncherExe)) {
    throw "Expected launcher not found: $LauncherExe"
}
Copy-Item -LiteralPath $LauncherExe -Destination (Join-Path $PayloadDir "Skeleton.exe") -Force

# The windowed GUI is intentionally separate from the genuine console entry.
# Reuse the same pinned interpreter and source tree; no extra downloads.
$ConsoleArgs = @($PyInstallerArgs)
$WindowFlagIndex = [Array]::IndexOf($ConsoleArgs, "--windowed")
$ConsoleNameIndex = [Array]::IndexOf($ConsoleArgs, "Skeleton")
$ConsoleEntryIndex = [Array]::IndexOf($ConsoleArgs, $EntryPoint)
if ($WindowFlagIndex -lt 0 -or $ConsoleNameIndex -lt 0 -or $ConsoleEntryIndex -lt 0) {
    throw "Unable to derive canonical offline console build"
}
$ConsoleArgs[$WindowFlagIndex] = "--console"
$ConsoleArgs[$ConsoleNameIndex] = "SkeletonOffline"
$ConsoleArgs[$ConsoleEntryIndex] = $ConsoleEntryPoint
& python @ConsoleArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller offline console build failed"
}
$ConsoleExe = Join-Path $LauncherDist "SkeletonOffline.exe"
if (-not (Test-Path -LiteralPath $ConsoleExe)) {
    throw "Expected offline console not found: $ConsoleExe"
}
# Check that the frozen build can actually reach both generator graphs.
# All commands run without a model, project input or web connection.
& $ConsoleExe creator --check
if ($LASTEXITCODE -ne 0) { throw "Frozen desktop game builder could not open" }
$ExpeditionZip = Join-Path $BuildRoot "jeeves-sample.zip"
& $ConsoleExe expedition --seed 84 --rooms 5 --godot --out $ExpeditionZip --json | Out-Null
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ExpeditionZip -PathType Leaf)) {
    throw "Frozen Jeeves expedition replay or ZIP publication failed"
}
# Verify the installed command graphs and actual outputs. A missing evidence
# section must keep release certification closed even when simulation succeeds.
$QualityJson = & $ConsoleExe quality-lab $ExpeditionZip --trusted-local-operator --json
if ($LASTEXITCODE -ne 0) { throw "Frozen Jeeves project review failed" }
$Quality = $QualityJson | ConvertFrom-Json
if ($Quality.source_sha256 -ne (Get-FileHash -LiteralPath $ExpeditionZip -Algorithm SHA256).Hash -or
    $Quality.release_certified -ne $false -or $Quality.simulation.extracted -ne $true) {
    throw "Frozen Jeeves review did not match the generated expedition"
}
$EncounterJson = & $ConsoleExe encounter-lab --seed 9 --route direct --json
if ($LASTEXITCODE -ne 0 -or ($EncounterJson | ConvertFrom-Json).status -cne "escaped") {
    throw "Frozen encounter replay failed"
}
$TradeJson = & $ConsoleExe economy-lab --json
if ($LASTEXITCODE -ne 0 -or ($TradeJson | ConvertFrom-Json).status -cne "traded") {
    throw "Frozen crafting and market simulation failed"
}
$VoyageJson = & $ConsoleExe frontier-voyage preview --json
if ($LASTEXITCODE -ne 0 -or ($VoyageJson | ConvertFrom-Json).receipt.result.won -ne $true) {
    throw "Frozen voyage did not reach its destination"
}
$TimesPath = Join-Path $BuildRoot "timer-sample.json"
$TimesSample = @{
    schema = "skeleton.room.times.v1"
    project_sha256 = $Quality.source_sha256
    activity = 0
    target_ms = 2000
    times_ms = @(1800, 2000, 2500, 1900)
}
[IO.File]::WriteAllText($TimesPath, ($TimesSample | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
$PacingJson = & $ConsoleExe playtest-times $TimesPath --trusted-local-operator --json
if ($LASTEXITCODE -ne 0 -or ($PacingJson | ConvertFrom-Json).pacing.on_time_percent -ne 75) {
    throw "Frozen Game Room timer analysis failed"
}
$FieldZip = Join-Path $BuildRoot "jeeves-field.zip"
$FieldPreview = & $ConsoleExe mechanic-game combat --variant 2 --genre puzzle --out $FieldZip --json
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $FieldZip -PathType Leaf)) {
    throw "Frozen Mechanic Lab rule resolution or Godot export failed"
}
$FieldReceipt = $FieldPreview | ConvertFrom-Json
if ($FieldReceipt.archive_sha256 -ne (Get-FileHash -LiteralPath $FieldZip -Algorithm SHA256).Hash -or
    $FieldReceipt.input.family -cne "combat" -or $FieldReceipt.input.variant -ne 2) {
    throw "Frozen Mechanic Lab output did not match the selected rule"
}
foreach ($Workshop in @("sprite", "mesh", "frontier", "delve", "quest", "arcade", "tides", "sky")) {
    $WorkshopZip = Join-Path $BuildRoot "$Workshop-sample.zip"
    $WorkshopPreview = & $ConsoleExe workshop $Workshop --trusted-local-operator --out $WorkshopZip --json
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $WorkshopZip -PathType Leaf)) {
        throw "Frozen workshop export failed for $Workshop"
    }
    $WorkshopReceipt = $WorkshopPreview | ConvertFrom-Json
    if ($WorkshopReceipt.workshop -cne $Workshop -or -not $WorkshopReceipt.saved -or
        $WorkshopReceipt.archive_sha256 -ne (Get-FileHash -LiteralPath $WorkshopZip -Algorithm SHA256).Hash) {
        throw "Frozen workshop verification failed for $Workshop"
    }
}
$CollectionPath = Join-Path $BuildRoot "Game-Room.html"
$CollectionArgs = @("collection", $ExpeditionZip, "--trusted-local-operator", "--json")
$CollectionPreview = & $ConsoleExe @CollectionArgs
if ($LASTEXITCODE -ne 0) { throw "Frozen Game Room preview failed" }
$CollectionDigest = ($CollectionPreview | ConvertFrom-Json).plan_sha256
$CollectionResult = & $ConsoleExe @CollectionArgs --accept-plan $CollectionDigest --out $CollectionPath
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $CollectionPath -PathType Leaf) -or
    ($CollectionResult | ConvertFrom-Json).file_sha256 -ne (Get-FileHash -LiteralPath $CollectionPath -Algorithm SHA256).Hash) {
    throw "Frozen Game Room export failed"
}
$RemixPath = Join-Path $BuildRoot "Frontier-Editor.html"
$RemixArgs = @("workshop", "frontier", "--editor", "--trusted-local-operator", "--out", $RemixPath, "--json")
$RemixResult = & $ConsoleExe @RemixArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $RemixPath -PathType Leaf)) {
    throw "Frozen campaign editor export failed"
}
$RemixReceipt = $RemixResult | ConvertFrom-Json
if (-not $RemixReceipt.saved -or $RemixReceipt.editor_sha256 -ne (Get-FileHash -LiteralPath $RemixPath -Algorithm SHA256).Hash) {
    throw "Frozen campaign editor digest mismatch"
}
$DragonArgs = @("dragon-game", "--trusted-local-operator", "--original", "--genre", "exploration", "--rooms", "4", "--json")
$DragonPreview = & $ConsoleExe @DragonArgs
if ($LASTEXITCODE -ne 0) { throw "Frozen Dragon original preview failed" }
$Plan = ($DragonPreview | ConvertFrom-Json).plan_digest
if ($Plan -notmatch '^[a-f0-9]{64}$') { throw "Unexpected Dragon preview digest" }
$DragonZip = Join-Path $BuildRoot "dragon-sample.zip"
& $ConsoleExe @DragonArgs --accept-plan $Plan --out $DragonZip | Out-Null
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $DragonZip -PathType Leaf)) {
    throw "Frozen Dragon plan replay or ZIP publication failed"
}
& $ConsoleExe story --list --json | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Frozen story catalog could not be opened" }
$WorldProject = "studio_arena_fighting_glacial_fjord"
$WorldPreview = & $ConsoleExe world-tools --trusted-local-operator --example $WorldProject
if ($LASTEXITCODE -ne 0) { throw "Frozen Jeeves world preview failed" }
$WorldProof = $WorldPreview | ConvertFrom-Json
if ($WorldProof.proof_digest -cnotmatch '^[a-f0-9]{64}$' -or
    $WorldProof.file_write_performed -ne $false -or
    $WorldProof.graph.steps[0].request.arguments.project_id -cne $WorldProject) {
    throw "Frozen Jeeves world preview did not verify the requested project"
}
$ScenePreview = & $ConsoleExe scene-schedule --trusted-local-operator --project $WorldProject --example
if ($LASTEXITCODE -ne 0) { throw "Frozen scene schedule preview failed" }
$SceneProof = $ScenePreview | ConvertFrom-Json
if ($SceneProof.schedule_digest -cnotmatch '^[a-f0-9]{64}$' -or
    $SceneProof.file_write_performed -ne $false -or $SceneProof.replay_verified -ne $true -or
    $SceneProof.project_id -cne $WorldProject -or $SceneProof.scene_count -lt 1) {
    throw "Frozen scene schedule did not replay the requested project"
}
Copy-Item -LiteralPath $ConsoleExe -Destination (Join-Path $PayloadDir "SkeletonOffline.exe") -Force
} finally {
    Pop-Location
    $env:PYTHONPATH = $PreviousPythonPath
}


$CompilerCandidates = @(
    (Join-Path $env:ProgramFiles "Inno Setup 7\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 7\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe")
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

if (-not $CompilerCandidates) {
    throw "ISCC.exe not found. Install Inno Setup 7 (recommended) or Inno Setup 6."
}
$Iscc = $CompilerCandidates | Select-Object -First 1

Write-Host "==> Compiling Windows setup executable with $Iscc"
$InnoArgs = @(
    "/DAppVersion=$Version",
    "/DVersionInfoVersion=$VersionInfoVersion",
    "/DPayloadDir=$PayloadDir",
    "/DOutputDir=$StagedOutputDir",
    $InstallerScript
)
& $Iscc @InnoArgs
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compilation failed"
}

$Installer = Get-ChildItem -LiteralPath $StagedOutputDir -Filter "Skeleton-Setup-*-windows-x64.exe" |
    Sort-Object LastWriteTimeUtc -Descending |
    Select-Object -First 1
if (-not $Installer) {
    throw "Windows installer output was not produced"
}

$Hash = Get-FileHash -Algorithm SHA256 -LiteralPath $Installer.FullName
$HashPath = "$($Installer.FullName).sha256"
"$($Hash.Hash.ToLowerInvariant())  $($Installer.Name)" | Set-Content -LiteralPath $HashPath -Encoding ascii

# Never overwrite an existing release or checksum. File.Move without the
# overwrite option also refuses a collision that appears after the early check.
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
if ($Installer.Name -ne [IO.Path]::GetFileName($PublishedInstaller)) {
    throw "Compiled installer name does not match the expected version"
}
[IO.File]::Move($HashPath, $PublishedHash)
try {
    [IO.File]::Move($Installer.FullName, $PublishedInstaller)
} catch {
    throw "Installer publication failed after the checksum was written to $PublishedHash. Preserve it and resolve the publication failure before rebuilding. $($_.Exception.Message)"
}
$Installer = Get-Item -LiteralPath $PublishedInstaller

Write-Host ""
Write-Host "Windows installer built successfully:"
Write-Host "  $($Installer.FullName)"
Write-Host "  SHA256 $($Hash.Hash)"

}
finally {
    & subst $ShortDrive /D | Out-Null
}
