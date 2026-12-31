# Guarded local operator

`python scripts/provision_guarded_local.py` creates one fresh `full-guarded-local`
installation through the existing Compose, model deployment, reviewer, source
migration and application owners. Run it from the exact committed checkout that
produced the four role images. Host Python 3.11 and the native Docker CLI are
sufficient on Windows 11 x64 or Linux amd64. Docker must expose its Linux engine;
no Ubuntu distribution or WSL Linux Docker CLI is assumed.

The default `--phase inspect` reads inputs and observations. Explicit
`--phase all` performs the installation and a real authenticated chat exercise.
The command never adopts an ordinary-profile deployment, existing source
namespace, old writer generation, arbitrary image tag or foreign volume. The
native Windows Studio application and its Windows Godot binary do not qualify
the separate Linux container application.

## Inputs

Build all four roles with `scripts/build_guarded_images.py` from the chosen
commit. Supply its public `guarded-images.env` and `image-build-receipt.json`.
The operator compares the committed source/tree, actual immutable Linux image
IDs, configured role identities and executed, physically retired import probes.
Every helper, canonical provisioning script and Compose file used must match that
same commit. Uncommitted fixes require a new committed build.

The dedicated readonly download cache must contain the three existing pinned
Qwen3/Qwen2.5/llama.cpp downloads and
`Godot_v4.6-stable_linux.x86_64.zip`. The Godot archive must match the Linux SHA512
pin in `scripts/windows/SkeletonFirstInstall.psm1`. It is explicitly selected
operator tooling; its observed extracted SHA256 does not manufacture global
artifact-plane admission. No GGUF or runtime download occurs implicitly.

Supply a dedicated semantic cache with the model and tokenizer in
`machine/ai_local_embedding_provisioning.json`. Alternatively add
`--download-embeddings` with `--phase prepare` or `all` to acquire those two
exact catalog artifacts. Existing files must verify; partial files are retained
and denied. This flag cannot mutate anything in `inspect` mode.

The real startup account is a private JSON file containing exactly `email` and
`password`. Use a normalized lowercase email and a password of 8–72 UTF-8 bytes.
Registration uses the application's existing `default` tenant and performs its
canonical authenticated actor onboarding before returning a token. Default
registration creates a viewer. For the first owner of a fresh local installation,
explicitly add `--bootstrap-owner` to the invocation. The existing auth owner's
paired seed credential policy then requires at least 16 password characters,
while registration retains its 72 UTF-8 byte ceiling. The operator passes only
the exact chosen account through the existing backend seed controls; it never
updates Mongo roles directly or manufactures a JWT. Without this flag, obtain any
required editor/admin authorization through the existing explicit role owner
before game-build acceptance. Do not use a qualification fixture identity. Credentials never belong in command arguments,
public environment files, source archives or logs.

Keep the account file under an independently restricted directory. On Windows,
use `scripts.guarded_operator.private_path(directory, directory=True,
create_acl=True)` immediately after creating its directory and before writing
credentials. It sets and independently checks a protected current-user-only ACL.
Use the same helper on the account file with `create_acl=True`. On POSIX use an
owned 0700 directory and a regular, unlinked 0600 file. A private terminal can
collect the password through Python `getpass`; avoid shell history and editor
backup files containing credentials.

A Windows invocation, with paths as examples:

```powershell
python scripts/provision_guarded_local.py `
  --source-ref HEAD `
  --images-env C:\Users\Raymo\Skeleton-guarded-images\guarded-images.env `
  --build-receipt C:\Users\Raymo\Skeleton-guarded-images\image-build-receipt.json `
  --operator-root C:\Users\Raymo\Skeleton-guarded-operator `
  --cache-root "$env:LOCALAPPDATA\Skeleton\downloads\pinned-local-ai-20261202" `
  --embedding-cache-root "$env:LOCALAPPDATA\Skeleton\downloads\pinned-semantic" `
  --account-file C:\Users\Raymo\Skeleton-private\startup-account.json `
  --phase inspect
```

Repeat the same invocation with `--phase all` to execute. Add
`--download-embeddings` when explicitly acquiring the semantic cache. POSIX uses
the same arguments with POSIX absolute paths. The operator root must be new
under an existing parent on first execution; subsequent invocations must use the
same root, nonce, source, image IDs, caches, chosen account and
`--bootstrap-owner` choice. The flag defaults false and cannot be enabled later
on a retained installation. The image env is
public; the operator env, Compose override, phase observations and acceptance
token are private.

## Executed phases

1. Create nonce/source/role-labelled external Linux volumes. Independently
   inspect existing exact-labelled volumes, service images, users, mounts and
   networks before resuming. Every Compose call passes **both** the public image
   env and private operator env plus the private override. The override declares
   external native/semantic aliases instead of Windows bind-path interpolation.
2. Observe the admitted Mongo image's actual `mongodb` UID. Create fresh Mongo
   root credentials and replica key, private role/data directories and a canonical
   source binding. Chroma data uses its declared UID 10001. No consumer receives
   a Docker socket or operator volume.
3. In a bounded known Linux job, verify and provision the readonly model cache
   with the existing acquisition owner. Normalize its generic CLI deployments
   into typed RAW `jeeves`/`jeeves-reviewer` deployments with empty extra arguments,
   context 4096 and reviewed KV limits. Admit actual fixed-environment native
   sessions, record their pins and physically close them. Execute the real pinned
   semantic model and Linux Godot core/version probe. Reobserve native sessions
   under the actual engine/reviewer UIDs and execute embeddings as engine UID.
   Model directories become 0700 owned by engine 21028/reviewer 21027; the public
   Godot directory and binary are 0555. Backend 21029 cannot traverse the models.
4. Start only authenticated Mongo members. Observe their final replica-aware
   processes, initialize exactly `guarded-local` with `mongo-0/1/2:27017`, persist
   the actual `replicaSetId`, and independently observe one PRIMARY and two
   SECONDARY members. Invoke canonical `publish_fresh_migration` before source
   namespaces, then `create_scoped_source_principals`; authenticate the scoped
   principals and verify migration-write denial and custody `purge_at` TTL indexes.
5. Generate a fresh operator CA, distinct reviewer/source Ed25519 signers and
   separate mTLS server/client keys. Reviewer DNS is `local-reviewer`, listener
   `0.0.0.0:8463`; engine/backend listen on `0.0.0.0:8001`. Compute the actual
   client certificate fingerprint and canonical review-policy hash. Only the
   operator volume retains the CA private key. Role manifests/files are 0600 in
   separate 0700 UID-owned directories. The engine explicitly includes the exact
   canonical chat evidence instruction policy. Parse engine/backend manifests
   under their actual UIDs before service startup. When explicitly requested, the
   validated chosen seed email/password are stored only in the private backend
   role manifest's existing `GAMEFORGE_SEED_ADMIN_EMAIL` and
   `GAMEFORGE_SEED_ADMIN_PASSWORD` environment fields. Engine/reviewer files and
   receipts receive neither credential.
6. Start reviewer, Chroma and source-ready backend. Authenticate/register and
   explicitly onboard the chosen actual account through existing HTTP routes.
   Explicit owner bootstrap uses canonical login/seed behavior; an exact
   `400 {"detail":"Email already registered"}` signup response permits login
   fallback. The authenticated `/api/auth/me` observation must prove the same
   account, tenant `default`, and role `admin` when the flag is set. The final
   observation rechecks that live identity; admin authentication does not certify
   the remaining product acceptance gates. Start engine within the source-first retrieval window; require actual backend
   and engine readiness, then start frontend. No automatic writer replacement or
   restart is used to make this ordering succeed.
7. Run the committed `scripts/ai_chat_installed_smoke.py --exercise` using its
   private token file. Require an actual model-backed conversation completion,
   canonical persistence, replay verification and current full guarded readiness.

The loopback defaults are frontend `3000`, backend `8001` and engine `8010`.
Confirm they are available before execution. Mongo, reviewer and Chroma are not
published on the host. The production browser bundle uses the frontend's
same-origin nginx ingress for application and engine APIs; the separate backend
and engine loopback ports serve the existing operator and diagnostic clients.

## Holds, resumption and recovery

Completed phases are private observations, never readiness authority. Every
invocation revalidates committed inputs and resource custody; successful final
execution also reobserves current backend/engine health. `prepare`, `mongo`,
`roles`, `activate` and `verify` stop after the named cumulative phase.

The installation keeps create-only phase-start/completion files. A role,
identity or artifact job interrupted before completion leaves an explicit hold:
never delete its marker or overwrite keys, artifacts, volumes or credentials to
force a retry. Audit the actual private contents and physical process state.
Exact completed Mongo migration/principal creation can resume under the observed
replica identity; uncertain `.prepared` principal credentials remain held. An
initialized replica whose identity was not persisted is held for audit.

Native admission probes can repeat after their exact labelled physical children
are retired. Each one-off job has a random exact container identity plus the
installation nonce; timeout/cancellation retires and independently verifies
absence of that job. Consumer state is retained. No `down -v`, foreign cleanup,
automatic stale-session retirement, namespace wipe or credential reassignment is
part of this installer.

An unclean backend writer death can retain source custody. Inspect its canonical
writer/migration recovery evidence and use the existing audited operator process;
clock expiry or process absence does not authorize session takeover. A
`retrieval-held` phase likewise requires inspection and an explicit reviewed
recovery. The installer does not restart an active generation automatically.

The explicit backend seed configuration remains active across worker starts in
this same fresh generation, following the existing auth owner's semantics.
Its private credentials are not a one-use token. Password/role rotation requires
the existing explicit operator process; this installer will not alter its
create-only role manifest or adopt another deployment.

Certificates expire after 29 days. Renewing trust requires explicit operator
certificate/policy re-admission and the corresponding safe consumer drain; this
command will not overwrite an existing trust generation. Preserve the operator
volume and private receipts in the existing backup/recovery process. Do not
restore old mutable databases over a newer active source generation.

A completed installer exercise does **not** certify trained review quality,
enterprise readiness or complete product acceptance. Finish the real browser
journey, review and memory/source mutation checks, physical stop/restart and
retrieval recovery, and original game build/play acceptance before reporting the
installed application fully qualified. The command reports those remaining gates
explicitly and keeps `full_stack_qualified` false.

## Diagnose sources before activation

After the `mongo` and `roles` phases, leave all three retained Mongo members
running. To inspect the source state without starting the app, use the
original checkout and its own image and operator records.

```powershell
python scripts/manage_guarded_local.py diagnose --limit 1000 `
  --source-ref THE_ORIGINAL_40_CHARACTER_COMMIT `
  --images-env C:\Users\Raymo\Skeleton-guarded-images\guarded-images.env `
  --build-receipt C:\Users\Raymo\Skeleton-guarded-images\image-build-receipt.json `
  --operator-root C:\Users\Raymo\Skeleton-guarded-operator
```

The Windows wrapper accepts `-Action Diagnose -SourceLimit 1000` with the
same four installation arguments described below. The limit spans all
source collections and defaults to 10,000 rows. Valid values are 1–10,000.
Each job mounts only its own role volume read-only. The jobs check for
distinct authenticated principals on the same primary. Only the engine
job counts actors and checks their source epochs. Output omits account
names, source values, identifiers and role fingerprints.

An `observed` result (exit 0) means every actor found had a stable epoch,
including an empty scan with zero actors. A `review` result (exit 2) flags
missing, unstable or invalid epochs, malformed sources or a scan over the
limit. Truncated scans and malformed sources omit actor totals by returning
null. A `held` result (exit 2) means the checks could not be completed.
Check the retained installation and member health before retrying. A
larger limit can help a truncated scan. The reads are sequential and can
overlap concurrent changes. No result proves writer quiescence, performs
migration, authorizes activation or qualifies AI or reviewer readiness.

## Daily application controls

After the original `roles`, `activate` and real-chat `verify` phases completed,
use `scripts/manage_guarded_local.py` with `status`, `start` or `stop`. Supply the
same committed checkout, source reference, public image environment, build
receipt and private operator root. Daily controls do not require the original
download caches, account file or acceptance bearer token. Runtime owners still
verify their mounted artifact and trust manifests; no token is renewed and no
new role, writer generation or service container is provisioned.

```powershell
python scripts/manage_guarded_local.py start `
  --source-ref THE_ORIGINAL_40_CHARACTER_COMMIT `
  --images-env C:\Users\Raymo\Skeleton-guarded-images\guarded-images.env `
  --build-receipt C:\Users\Raymo\Skeleton-guarded-images\image-build-receipt.json `
  --operator-root C:\Users\Raymo\Skeleton-guarded-operator
```

`start` observes the retained authenticated replica identity, checks a stopped
backend's old source session is closed and stable, then starts the existing
services in source-first order. It requires current backend/engine readiness
and a real frontend response. An active old writer, missing original container,
forced prior exit or changed source/image binding requires operator review.
It never replaces the missing container or retires the old writer.

`stop` closes frontend admission, stops the engine and backend, and independently
reads the exact same source-session identity to require `closed` with no writing
epoch before stopping reviewer, retrieval and Mongo. A forced or uncertain exit
retains the remaining dependencies for inspection. Supervised roles ordinarily
exit 143 after forwarding SIGTERM and retaining their child's exit; that number
alone is not proof of source closure or internal engine drainage. An already
stopped installation reports physical absence without inventing a historical
source-close receipt. `status` and `stop` can inspect exact partially started
installations without modifying held phase markers.

On every invocation the operator inspects Docker's current endpoint before
contacting the daemon and keeps all commands on that local socket or named
pipe. Select the Docker Desktop Linux context before launch. Existing shell
settings for development ports, Compose, image references and volume aliases
are ignored. The installation uses its original private volumes and published
loopback ports. A change to a different Docker context during startup cannot
redirect an in-progress operation.

Reopening an already running stack checks the replica identity, live source
writer, retained services and frontend again. A status response can report
individual running services while readiness is false. Check that all original
installation phases completed, the frontend is responding, and the original
replica and writer are available. A forced prior exit still requires inspection
even when all containers have since stopped.

The Windows wrapper `scripts/windows/guarded-app.ps1` exposes `-Action Open`,
`Start`, `Stop`, `Status` and `Diagnose`, with `-OperatorRoot`, `-ImagesEnv`, `-BuildReceipt`
and the exact `-SourceRef`. It uses the checkout's native Python environment
when available and can run the daily controls with an existing system Python
3.11 or newer, including an all-users Python installation. Keep each operator
directory private to the Windows account that created it. The wrapper can
open the installed Docker Desktop and wait
for its local Linux runtime. `Open` launches only `http://127.0.0.1:3000/` after
current readiness. Desktop shortcuts contain these nonsecret paths; private
credentials and tokens never belong in shortcut arguments. A per-process
execution-policy option may launch this script; it does not change machine policy.
Lifecycle receipts retain `qualified=false`: actual physical stop/restart and
product acceptance remain separate evidence.
