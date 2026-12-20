# Guarded local deployment

`docker-compose.guarded.yml` describes the local guarded roles with separate
identities, three authenticated Mongo members and persistent state. It is a
**standalone image-only Compose model**, not an override for the ordinary
`docker-compose.yml`. The normal installer and its legacy Chroma startup hold
remain in force. A rendered Compose file is not installation or model-quality
qualification.

The selected laptop must be connected before an installation can be verified.
Linux and Windows with Docker Desktop's WSL 2 backend are candidate hosts for this
profile. Keep private operator files and artifact manifests on a Linux filesystem
where numeric ownership and private file modes are enforced. The native Windows
PowerShell game-studio bootstrap is a different product path; it does not install
this guarded Mongo/reviewer deployment.

## Prepare the installation

The guarded roles have a dedicated build recipe. From a Git checkout of the
reviewed source commit, with Docker Desktop connected to its **Linux** engine,
run this with the installed Python 3.11 (replace the commit and output path):

```powershell
python scripts/build_guarded_images.py --source-ref REVIEWED_COMMIT --output-directory "$env:USERPROFILE\Skeleton-guarded-images"
```

The command needs at least 8 GiB of free workspace by default. It archives the
committed public source into tar contexts, preserving Linux filename case when
run from Windows. It builds known engine/reviewer/backend targets from the pinned
Python 3.11 glibc base and reuses the existing production frontend build. Separate
backend and engine dependency graphs preserve their different bcrypt requirements.
Builds include the declared semantic/Chroma dependencies; they do not acquire
weights or create source deployment authority, private keys or role volumes.

Successful output includes `image-build-receipt.json` and `guarded-images.env`.
The latter contains immutable **local Docker image IDs**, such as
`sha256:...`, usable only in the Docker engine where they were built. These are
not registry manifest digests. Import/UID probes exercise the exact role user,
read-only filesystem and bounded temporary mounts without a network or model.
The frontend probe also runs its actual entrypoint and validates nginx under
the guarded numeric UID. A failed build or probe publishes no successful image
environment. Build/import success does not establish product or laptop readiness.

Compose accepts both the public image environment and the separate private
operator environment; keep private role material outside the image build output:

```sh
docker compose --env-file /path/to/guarded-images.env --env-file /path/to/private/guarded.env \
  -f docker-compose.guarded.yml --profile full-guarded-local config --quiet
```

The operator must supply these actual dependencies before starting the roles:

- Admitted **immutable local image IDs or digest-pinned production images** for engine, backend, reviewer and
  frontend, supplied through `SKL_GUARDED_{ENGINE,BACKEND,REVIEWER,FRONTEND}_IMAGE`.
  The engine needs the pinned local semantic embedding dependencies, and the
  backend needs the qualified thin Chroma HTTP client. Ordinary image builds do
  not establish these additional dependency or role-permission requirements.
- Pinned native model/runtime files in `SKL_GUARDED_NATIVE_DIR`, and pinned semantic
  embedding files in `SKL_GUARDED_EMBEDDING_DIR`. These are persistent files on the
  laptop, not temporary Cloud model paths. Neither role downloads weights at boot.
- Three separate external role volumes, selected by
  `SKL_GUARDED_{ENGINE,BACKEND,REVIEWER}_ROLE_VOLUME`, containing only that role's
  admitted manifest and keys. Their root directories must be owned by the matching
  numeric UID, mode `0700`; private regular files must be mode `0600`. The roles
  run as reviewer `21027`, engine `21028` and backend `21029`. Operator-controlled
  images must let those UIDs read application code and execute pinned binaries.
  Do not mount a shared secret directory or the Docker socket into a role.
- The private Mongo role volume `SKL_GUARDED_MONGO_SECRETS_VOLUME`, with
  `replica-key`, `username` and `password`. The Mongo image must be able to read
  these with its actual Mongo UID; the keyfile must satisfy Mongo's private-file
  permission checks. No credentials are placed in Compose command arguments.
- Distinct pre-created Mongo member data/config volumes, engine/backend state
  volumes and a Chroma `/data` volume. Each `SKL_GUARDED_*_VOLUME` variable in the
  file names an external admitted volume. Provision correct writable ownership
  before boot; Compose does not silently adopt legacy volumes or change owners.

Resource limits in the file are admission ceilings, not a hardware benchmark.
Measure actual model/KV/runtime memory and persistent disk requirements on the
laptop; accommodate the three Mongo journals, images, both trained model artifacts,
semantic artifacts and future updates. The bounded CPU prototype configuration
must not be presented as GPU acceleration or general model-quality qualification.

## Establish source custody

For a fresh installation, start **only** the Mongo members first:

```sh
docker compose --env-file /path/to/private/guarded.env -f docker-compose.guarded.yml \
  --profile full-guarded-local up -d mongo-0 mongo-1 mongo-2
```

Initialize the authenticated replica set explicitly under operator custody with
member addresses `mongo-0:27017`, `mongo-1:27017`, `mongo-2:27017` and set name
`guarded-local`. The member health check deliberately remains unhealthy until a
primary and actual replica topology exist. It does not initialize a set or create
an approved source migration.

Use the existing `skeleton.app.guarded_migration` operator functions to admit the
actual source deployment and create generation-scoped service principals. Bind
all three source database names, the real reviewed release, the actual replica
set and protected migration record. The initial actor must be created through the application's authenticated
onboarding path described below. Do not insert a fixture actor or reset a
`WRITING` epoch to make startup pass. An upgrade additionally requires
verified backups, restore evidence and retirement of old writer processes,
credentials and sessions before its source generation is admitted.

For an old Chroma installation, preserve the existing container's actual `/data`
and the legacy `chroma_data` volume separately. Restore one verified selected
source into the new admitted volume; do not merge or overwrite stores. The new
file mounts `/data`, while the ordinary profile's historic volume remains intact.

### Guarded retrieval upgrade

Rebuild the backend, engine and reviewer images together. The guarded
extras pin HTTPX 0.29.0 for the Chroma v2 transport. New image probes reject
the old `chromadb-client` package and its unpatched `orjson` dependency
(PYSEC-2026-4403 through PYSEC-2026-4406). Use a clean environment for a
source install. Updating requirements in place can leave these packages
installed. The server image, index names, embedding identity and Mongo
authority are unchanged. The reported client version now identifies HTTPX.

The RAG client checks the default tenant and database, heartbeat and API
version before admitting a collection. Requests use the configured endpoint
directly with redirects disabled. Failed identity checks leave protected
retrieval unavailable. Check the endpoint, credentials and image versions
before retrying. Preserve Mongo and both Chroma backups during recovery.
Recheck both phases of `tests/test_guarded_chroma_live.py` on isolated
qualification data across an actual server restart before accepting an
upgrade. This test covers retrieval only. Retain the previous approved
release for recovery and keep guarded access closed if its dependencies
cannot pass the security checks.

## Start and verify

Role manifests are read by one known composition entrypoint:

```text
python -m skeleton.app.guarded_stack engine   --supervise --manifest /run/skeleton/engine.json
python -m skeleton.app.guarded_stack backend  --supervise --manifest /run/skeleton/backend.json
python -m skeleton.app.guarded_stack reviewer --supervise --manifest /run/skeleton/reviewer.json
```

Known-role supervision restarts a completed intentional native-session renewal
with the same operator artifact/policy pins and fresh process custody. The old
activation is held and physically drained before its replacement reattests
sources and reviewer. Unexpected startup or custody failure remains a hold.

Set manifest listeners to the corresponding container port (`8001` for engine and
backend; `8463` for reviewer). Internal client destinations use `skeleton`,
`local-reviewer`, `chroma` and the three Mongo hostnames. The frontend image must
have the correct loopback API origins embedded at build time. Published browser
ports default to frontend `3000`, backend `8001` and engine `8010`; they bind only
to `127.0.0.1`. Mongo, reviewer and Chroma are not published to the host. Only the backend also
has an outbound network for Dragon's existing authenticated, scoped web capture;
the inference and reviewer roles remain on the private internal network.

For a fresh installation, start the reviewer, Chroma and backend first after
Mongo/operator custody has been admitted:

```sh
docker compose --env-file /path/to/private/guarded.env -f docker-compose.guarded.yml \
  --profile full-guarded-local up -d local-reviewer chroma backend
```

The source-ready backend admits only `/`, `/api/auth/*`, `/api/health/*`,
`/_kube/*` and CORS preflights. Its diagnostic `/api/health/guarded` reports the
actual phase; `/api/health/ready` remains **503** and product calls stay held.
Register the chosen startup account through `/api/auth/register` and authenticate
through `/api/auth/login`, using private operator input rather than passwords in
command arguments. A usable token is withheld until canonical actor onboarding
succeeds. The account must match the engine manifest's startup actor and tenant.
This step precedes engine activation without manufacturing a fixture epoch.

Start the remaining selected profile only after those actual source/account
checks. Full retrieval waits for the engine for a bounded interval; if that
interval expires, inspect `retrieval-held` and perform an explicit reviewed
restart after repairing dependencies. The service does not silently grant
readiness or queue an indefinite fallback:

```sh
docker compose --env-file /path/to/private/guarded.env -f docker-compose.guarded.yml \
  --profile full-guarded-local config --quiet
docker compose --env-file /path/to/private/guarded.env -f docker-compose.guarded.yml \
  --profile full-guarded-local up -d
```

`guarded-local` excludes the full semantic Chroma profile. The manifest's selected
profile must agree. Both engine and backend depend on Mongo and the reviewer
process; **neither waits for the other's HTTP health**. Backend startup publishes
its live Mongo source custodian before it awaits engine embeddings while exposing only source admission and diagnostics. Engine
startup can therefore attest the writer after real HTTP account onboarding.
Frontend starts after both protected APIs become healthy.

The reviewer has no unauthenticated health shortcut and receives no generator
client private key. Its mTLS signed custody and exact pre/postflight decisions are
verified through the actual engine client. A process being started or an HTTP
health response does not establish correct policy judgments.

Before calling the laptop ready, run authenticated product journeys through the
real browser, source custodian, engine, trained model and separate reviewer;
exercise rejection, cancellation/drain, source changes, restart and replay. Full
retrieval also requires real semantic query, persistence/restart, canonical source
withdrawal and rebuild. Record exact source/image/artifact pins and the laptop's
observed results. A Cloud qualification cannot substitute for these target checks.

To stop without removing state:

```sh
docker compose --env-file /path/to/private/guarded.env -f docker-compose.guarded.yml \
  --profile guarded-local --profile full-guarded-local stop
```

Do not use `down --volumes` or delete an old deployment to force a new one to boot.
