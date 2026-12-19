# Local installation handoff — 2 December 2026

The installation work is on `integration/guarded-local-install-20261202`. It includes
all changes from the updated vertical integration branch through `820f8419f1`.
The development computer used for these changes is a Cloud computer. No laptop
connection or target-laptop installation has been observed.

## Continue on the laptop

Open the project in a **local Codex workspace** and continue the installation task
there. Confirm the operating system, the actual checkout/commit, available RAM and
disk, installed runtimes and running services before making changes. Preserve
existing projects, credentials, databases, volumes and model files. Use an isolated
checkout if the laptop already contains work in progress.

Read `AGENTS.md` and its twelve required contracts. Run the existing read-only
first-install checks and inspect the machine's existing installation. The normal
installer now supports `--require-ai` together with `--start`: base application
health cannot make that mode succeed while the configured AI provider is held.
That observation gate is not proof of an exercised model response.

Choose the appropriate existing installation path:

- [Windows first installation](windows-first-install.md) describes the native
  Windows Studio/API path and the WSL/Docker web-application path. These install
  different capabilities. Native Windows execution must be tested on Windows.
- [Guarded local deployment](guarded-local-deployment.md) describes the explicit
  local-only source/reviewer/model roles. Its standalone Compose file requires
  actual admitted role images, persistent model artifacts, private role files,
  replica-set/operator migration and authenticated actor onboarding. It does not
  create approved images, models, credentials or migration evidence automatically.

For the guarded profile, start the actual source owner and authenticated onboarding
before engine activation. Product requests stay unavailable while the actual
engine/retrieval dependencies are pending. Test a real new-user request, repeat
observations, cancellation, process restart, durable replay, file download and
native game execution before marking a capability usable. Keep observed target
results separate from Cloud fixtures and historical receipts.

## Changes already implemented

The installer now checks the backend's actual structured provider response and
requires the selected provider's observed readiness when requested. Native Windows
startup clears inherited hosted-provider credentials and unsafe local overrides,
recognizes only the expected application health response, and checks process
identity before reuse or stop. Stop retains its private custody receipt until
process exit and API-port closure are observed.

Protected execution now requires durable held admission followed by an explicit
start after source admission. Source polling is read-only. Majority source fencing,
signed live writer custody, bound pre/postflight review and backend delivery
serialization with revocation are wired through the existing owners. Protected
Mongo clients reject automatic retry settings. Local model sessions have explicit
bounded supervision and fresh-session reattestation.

The full retrieval owner uses pinned local semantic embeddings and real HTTP
Chroma with bounded first-request transport, canonical current-record validation,
private scope checks and persistent `/data`. Actual Cloud Mongo/ONNX/Chroma
persist/restart/rebuild checks have been executed; this does not certify the
laptop or production images.

## Remaining qualification holds

This branch must not be described as a complete full-capability installation:

- Guarded chat's current source reconstruction does not yet support every existing
  context option. Its full subject-memory inventory can differ from a turn's
  explicit selections. Code context, attachments and Dragon/crawler evidence need
  independently reconstructed source inputs and a closed trusted policy allowlist.
- Verified-response memory writeback still needs the delegated, epoch-fenced
  application writer. The engine's read-only source credential must not become a
  second unfenced writer to make that option appear available.
- External evidence withdrawal needs its actual source-owner revocation boundary;
  independent repeated reads alone do not establish atomic delivery ordering.
- Full guarded production images, durable laptop model provisioning, local role
  key/certificate creation and physical Windows/PowerShell execution remain target
  installation work. Temporary Cloud model files and test TLS keys are not shipped.

Unsupported or uncertain capabilities must remain held and report their actual
state. Fix and exercise these paths on the selected installation before claiming
end-user completeness or competitive superiority.
