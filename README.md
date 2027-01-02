# Tutolage Skeleton v16

A local-first game studio with Jeeves AI chat, Dragon web capture and reviewed
knowledge, original-world editing, human/AI play, and bounded policy training.
The application runs as a frontend, application API, canonical AI engine and MongoDB.

## Build a playable game

One CLI command and one HTTP route turn a natural-language brief into a Godot
4 project. The brief names genre, fantasy, core loop, and scope. The builder
commits a versioned design spec (`skeleton.game_design_spec.v1`), generates
levels, encounters, economy, combat, narrative hooks, animation clips, a VFX
catalog, and a kinematic vehicle proof, then materialises a Godot project. A
bounded repair loop reads checker or engine errors and retries up to three
times. Headless Godot, when installed, must boot the project and print
`CORE_LOOP_OK`.

```bash
python -m skeleton game "A small top-down shooter. Fantasy: ash tunnels. Core loop: clear packs and spend salvage. Scope: small prototype." --out ./build/ash --overwrite --playtest auto --json
```

The same build is `POST /api/v1/game/build` on the application created by
`create_app` (the only HTTP entry). It returns **202** with `job_id`,
`execution_id`, and `status_ref`. Poll `GET /api/v1/game/build/{execution_id}`
until `status` is `succeeded` or `failed`. The body accepts a string `brief`
or a `skeleton.projects.v1` object (`title`, optional `summary`, `genre`,
`constraints`). Actor and tenant come from the charter session
(`x-skeleton-tenant`, default `default`), not from the brief.
`{"brief": "...", "playtest": "off"|"auto"|"require", "max_rounds": 3, "include_files": false}`.
The route uses the forge charter. It does not write a server-side project
directory; pass `--out` on the CLI for a directory. Inline `files` stop at 8 MiB.

The build is kind `game.build` on the job queue. The canonical `skeleton.app_services.job_api` (merged in #4097) is the queue.
A bounded local fallback in `skeleton/forge/game_build_queue.py` also implements the
`enqueue` / `JobHandle` / `ctx.progress` contract in-process. The handler is
`build_playable_game`. Planner and QA hooks match Milestone C (#4118,
`fdb6f491f`): optional callables, no-op when omitted. A planner that changes
genre, engine, brief, or scope is discarded. QA `repair_requested` runs one
more proof pass, and only while the build deadline still has time left.
The result contract is `skeleton.game_builder_run.v1`. One deadline covers
materialisation, content, every prove round, the QA repair pass, and both
hooks. The HTTP route sends that budget as the job `timeout_s` (default
120 seconds, client maximum 120). Heartbeats use the same budget. The content bundle walks a five-act longform
to a completed ending: 8 chapters on a small brief, 120 on a large campaign.
The opening beat stays `hook-0`. An unfinished campaign fails the core loop.

`skeleton dev game build` is a workspace transport over that same
`build_playable_game` function. It forwards the workspace vision, era,
archetype, playtest mode, and repair mode. `python -m skeleton run` is the
operator-only ten-stage pipeline (era steering, blends, cockpit). It is not
the playable-game product. `POST /api/v1/gameforge/run` is a thin adapter
over `build_playable_game` that still returns the ten-stage body.
`skeleton/api/gameforge_routes.py` is not mounted. Its run handler re-exports
that adapter with the same charter gate; its intake handler stays until
nothing imports the module. `Harness.serve` calls `create_app`.

`playtest=require` fails the build unless Godot 4 boots the project and the
core loop marker is in the engine log. Set `SKELETON_GODOT_BIN` when the
binary is not on `PATH`. Golden briefs (top-down shooter, platformer, small
roguelike RPG) have targeted tests. CI coverage is being restored separately
by #4109 and extended by #4114; a local build must not be called fully
verified until the relevant tests and Godot smoke pass.

## Play and inspect a Forge export

In Studio, sign in, open the project notes and select **Mechanic lab**. Pick a
rule, run a preview and use **Compare changes** to test another input. **Draft
note** copies both results into an editable note. Save it to keep the comparison.
Editors and admins can select **Build a game**, choose a game style and press
**Build Godot project**. Use **Save ZIP** to download the project. When two
previews are visible the build uses comparison B. Your notes stay unchanged.

The game includes a field challenge based on the selected calculation. Press
H, then J, read the clue and press 1, 2 or 3. A correct answer awards 250
points once per run. The underlying combat, movement and level rules belong
to the chosen game style. Playtest the exported project before sharing it.

In Dragon, reviewed references can flag shared documents, repeated quotations
and years mentioned only in a note. Check the cited passage before reusing a
claim. These hints confer no permission to train or publish.

Export **Godot source** from Forge. Extract the ZIP into its own folder,
import `project.godot` in Godot 4 and press F5. Open the field guide with H.
While paused, C uses supplies after damage and V trades vitality for a bonus
on victory. Press N to toggle sound, M to reduce flashes and R to restart.
Read `PLAY.md` in each project for the goal and genre controls.

| Game | First move |
| --- | --- |
| Platformer | Move with A or D and jump with Space. Collect the crystals before reaching the landmark. |
| Puzzle | Move onto a pad with the arrow keys and press Space to enter the sequence. |
| Top-down shooter | Move with WASD, aim with the mouse and fire with a click. Q vents heat. |
| Roguelike | Approach a sentinel, strike with Space and dash with Shift. Collect the relic before leaving. |

These commands run in the Python checkout or installed Python package.
Replace the ZIP names with your own exports.

```sh
python -m skeleton app inspect-build current.zip --contracts --against previous.zip
python -m skeleton app inspect-build current.zip --check-layers --json
python -m skeleton games --help
python -m skeleton games world --show-map
python -m skeleton app ai-diagnostics --suite all --json
```

The inspector reads the archive as data. It checks the source manifest, lists
changed files and can replay the selected expedition rules against the installed
profiles. A failed check names the affected property. Compare with the builder
version used for that export. The optional layer tests check local validator
behavior under invalid inputs and recovery. They do not run the game or
approve a release. The diagnostics use bounded local examples and never
activate inference or approve a reviewer.

### Open the game builder

On Windows, open **Skeleton Game Builder** from the Start menu. From a
Python installation run `python -m skeleton app creator`. Choose a game,
set the controls, review the preview and play or save a new ZIP. The desktop
uses your local browser for play. No account or running model is required.

- **Jeeves Expedition** has 108 combinations of era, starting kit, map size
  and difficulty. Select a contract for extra goals. Try a speedrun, avoid
  damage, pursue salvage, collect signal shards or take on sentinels.
  Seeded contracts mix objectives. Each preview replays a winning route.
  Save a run in the browser or press F2 in Godot 4. Resume with the run
  JSON in either player (F3 in Godot) or use **Open design** in Creator.
  Creator regenerates the expedition and replays the moves before export.
  Changing a setting starts a new run.
- **Dragon Original** builds a platformer, action game or exploration map.
  Select **Level editor** under **Open**. Paint tiles, play the result
  and choose **Export Map**. Use **Edited map** in the desktop app to
  reopen that JSON file with the same base settings. Preview it again
  before saving. The ZIP includes a browser game and `godot/project.godot`.
- **Studio Story** opens the story, walkable world or rehearsal directly.
  Enable the route challenge for eight routes and their guide. Select the
  maze for a separate collectible game.
- **Mechanic Lab** offers 7,248 variants across 144 families. Choose a
  family, adjust the inputs and preview the results alongside the defaults.
  **Try challenge** plays the field question in your browser. To play the
  full platformer, puzzle, shooter or roguelike, extract the saved ZIP,
  import `project.godot` into Godot 4 and press F5. Press H and then J
  to open the challenge in the game.
- **Sprites** animates a scout, sprout, owl or beetle. Pick a kit, palette,
  frame rate, scale and padding. Play Lantern Trail, step through frames,
  inspect hitboxes or save a PNG. The project includes two palettes,
  animation resources, source pixels and an independently checked art ZIP.
- **3D props** builds six shapes in five arrangements. Set pigment, material,
  size, bounce and round segments. Rotate the model, toggle wireframe and
  save a GLB. Rounded props include lower-detail models. Try the physics
  scene in Godot 4.
- **Frontier** pairs 50 quest templates with 50 terrain generators. Choose
  chart size, fuel budget, palette and seed. Collect the gold signal and
  reach the gate. Press H for a route, U to undo and R to retry. The project
  includes a six-chapter campaign and 12 verified route segments.
- **Delve** builds a dungeon with numbered keys, locked doors, treasure
  and encounters. Pick a room layout, map size, terrain, difficulty, door
  count, treasure budget, palette and seed. Reach the warden before the
  torch runs out. H shows the solution, U undoes a turn, M changes zoom,
  P replays your moves and R starts over. The ZIP includes the Forge plan,
  route, tile checks, loot records and both players.
- **Quest** builds a four, six or eight chapter adventure in Lanternwake.
  Choose a homeland, crew role, cargo, fuel budget and target ending.
  Your choices change trust, fuel and the fate of the city. Edit the
  writing in the browser and export the revised HTML. The Godot project
  keeps the original script.
- **Arcade** builds three, five or seven Dragon stages. Combine action,
  exploration and platforming or choose one style. Set a linear, forked or
  open route, then pick a kit, theme and encounter counts. Use the browser
  editor to export individual maps. **Plan route** lets you pick the order
  of first clears and see XP, levels and skill points before you play.
  **Follow route** guides Next stage without awarding any clears. **Save plan**
  downloads a separate itinerary. **Load plan** checks that the campaign
  and maps match, skips stages you have since cleared and previews the
  remaining order. Choose **Follow route** to apply it. Keep your progress
  file separately. The ZIP includes a progression review.
  Grid paths show connectivity only. Test jumps and combat during play.
  Godot progress lasts for the session.
- **Sky** builds a Sky Atlas archipelago. Choose five to nine islands,
  chart aids, terrain detail, foliage, shadows and a Godot control profile.
  Pick a promise and steer by compass in the browser to find three endings.
  Explore freely in the separate Godot 4 project. The ZIP includes the
  session histories and replay checks. These leave device approval open.
- **Tides** builds a sailing course. Choose a coastline, light, wind,
  boat, course length, difficulty, sail color and seed. Steer between
  the markers and rescue the crew in your browser or Godot 4.

To edit a Frontier campaign, set a character on **Sprites**, then select
**Frontier → Preview remix editor**. Review and accept the combination.
**Open locally** starts the editor. **Save editor** makes an offline HTML
copy with the selected campaign, character and two costumes. Paint a chart,
move the beacon, set fuel, change the mission and try the result. The editor
checks for a walkable route through the beacon and gate on every chart.
Reachable treasure can still require more fuel than a direct crossing.
Keep the editor HTML and its **Save remix** JSON together. Reopen that JSON
in the same editor to keep working. Export the playable HTML or the combined
Godot and web ZIP from inside the editor.

For any tab, choose **Save design** to keep your settings in a new JSON
file. **Open design** also accepts Game Room mechanic inputs and unchanged
workshop or native Expedition ZIPs. The builder reads the settings and
rebuilds the ZIP locally before using it. It never executes imported code.
If a different builder version produces different bytes, open the extracted
`design.json` instead. Preview and accept again. Keep edited Dragon maps
separately and clear **Edited map** to save the base template.

Use **Build collection** to combine up to 32 distinct designs, expedition
runs, unchanged workshop ZIPs, project lists or editable bundles. Check
the rebuilt projects, then approve the plan. Choose **Save as** to export.

- **Playable HTML** opens the Game Room offline. Pin favorites, select
  **Collections** and reorder them. **Save collection HTML** keeps a smaller
  playable library. **Save project list** brings the pinned designs back
  to the desktop in that order, including their starting expedition runs.
- **Project list** saves a small JSON file for **Build collection**. It
  keeps the original settings. Save in-game edits and new moves separately.
- **Editable ZIP** includes the library, a project list, numbered inputs
  and the original project ZIPs. Extract and open `index.html` to play.
  To edit one design use **Open design** on a file in `inputs/`. To
  rebuild everything, select the bundle ZIP with **Build collection**.

To check pacing in Game Room, open **Playtest timer** above the game.
Choose a target, time the same task each run and select **Finish run** at
the goal. **Undo last** removes a mistaken finish. Each project activity
keeps its own 256-run history in this tab. Hiding the page or switching
activities cancels a live timer. Refreshing clears all times.

Use **Save times**, then **Playtests** in Game Creator to open the JSON.
The report shows the median, missed targets and, from four runs, an estimate
for the next run. After twelve runs it uses previous prediction errors
to estimate a range. Practice, different players and abandoned attempts
can bias these estimates. Times are self-reported. The report cannot
verify who played or certify completion. Playtest data stays out of shared
collections. The console reads the same file with
`python -m skeleton app playtest-times times.json --trusted-local-operator --json`.

Bundles are unsigned. The reader checks the file inventory and hashes,
then rebuilds from the inputs with the installed tools. No imported
HTML or script runs in the builder. Review the new result before saving.

To test a crafting recipe before adding it to a game, try the offline economy lab.

```sh
python -m skeleton app economy-lab --quantity 5 --ore 100 --coal 40 --tick 100 --price 50
```

Each ingot costs three ore and one coal before waste. Vary
`--waste-bps` (1000 means 10 percent), stock, time and unit price to see
which constraint prevents a trade. Try `--price 80` to see how a refused
sale affects the seller's inventory. Use `--json` for automated checks.
Exit code 0 indicates a sale, 1 a blocked scenario and 2 invalid settings.
Each run uses a fresh local economy.

Signal Deep keeps a timeline in the browser and Godot. Undo across rooms
with U, redo with Y or revisit a room you reached. Moving in a new
direction replaces the later path. Save a run to keep the selected moves.

Switching tabs preserves your settings until you close the window. A change
to the design clears your acceptance. The **Open** menu selects an activity
from the same reviewed ZIP without changing the design.

The Windows console also accepts the following creator commands. Replace
`python -m skeleton app` with the path to `SkeletonOffline.exe` in the install
folder. Choose a writable output folder outside Program Files.

```sh
python -m skeleton app creator --check
python -m skeleton app workshop sprite --list
python -m skeleton app workshop sprite --trusted-local-operator --set actor=owl --set gear=wings --json
python -m skeleton app workshop mesh --trusted-local-operator --set layout=ring --out ring.zip
python -m skeleton app workshop frontier --trusted-local-operator --set seed=84 --out reef.zip
python -m skeleton app workshop frontier --trusted-local-operator --editor --out reef-editor.html
python -m skeleton app workshop delve --trusted-local-operator --set layout=graph --set terrain=atoll --out atoll.zip
python -m skeleton app workshop quest --trusted-local-operator --set length=saga --out journey.zip
python -m skeleton app workshop arcade --trusted-local-operator --set chapters=7 --out relay.zip
python -m skeleton app workshop sky --trusted-local-operator --set navigation=guided --out atlas.zip
python -m skeleton app workshop tides --trusted-local-operator --set coast=atoll --out regatta.zip
python -m skeleton app collection journey.zip relay.zip regatta.zip --trusted-local-operator --json
python -m skeleton app expedition --resume run.json --godot --out continued.zip
python -m skeleton app expedition --resume run.json --at-room 2 --save-run branch.json
python -m skeleton app expedition --contract seeded --seed 84 --rooms 5 --era crystal --kit runner --out lighthouse.zip
python -m skeleton app dragon-game --trusted-local-operator --original --genre exploration --rooms 6 --json
python -m skeleton app godot-check --cases
```

To save a collection, repeat the preview with `--accept-plan DIGEST --out
library.html` using the returned `plan_sha256` and the same project order.
Use `library.zip` for an editable bundle or `library.json` for its inputs.
An optional `--title "My collection"` must match across preview and export.
For Expedition, add `--godot` to include the native player, design and run
with the browser game. A resumed run supplies its own settings.

Use `frontier --editor --hero owl.json` with a saved Sprites design or
replace the JSON path with an unchanged sprite project ZIP. Omit `--hero`
for the default character. An editor preview reports `editor_sha256` and
accepts `--accept-sha256` when saving its HTML file.

For a workshop preview omit `--out`. To export exactly what you reviewed,
repeat the command with `--accept-sha256 DIGEST --out project.zip`, replacing
DIGEST with the displayed archive SHA-256. Use `--design` with a saved design
or workshop ZIP and repeat `--set NAME=VALUE` for distinct overrides. Extract
a saved project and open `index.html` locally or import `project.godot` in
Godot 4 and press F5.

Review the Dragon preview, then repeat the same command with
`--accept-plan DIGEST --out island.zip`, replacing DIGEST with the displayed
`plan_digest`. To tune a build, include `--feedback playtest.json` in both
preview and export. For a reviewed local library use `--database LIBRARY
--owner OWNER --query QUERY` in place of `--original`. The operator checks the
review evidence again before saving. To inspect your own Godot project,
use `godot-check --trusted-local-operator PATH --json`. This runs static
checks only. Engine testing and release approval are separate steps.

### Build locally without a server

Use a new output filename in an existing writable folder. The exporter publishes
the complete ZIP with a no-replace rename on Windows or a hard link on Unix.

```sh
python -m skeleton app mechanic-game combat --list
python -m skeleton app mechanic-game combat --variant 2 --set attack=40 --genre puzzle --out tides.zip
python -m skeleton app inspect-build tides.zip --contracts --json
python -m skeleton app story --list
python -m skeleton app story studio_investigative_journalism_copper_mesa --campaign --maze --trusted-local-operator --out ledger.zip
```

Omit `--out` on a mechanic to preview it. Save that preview with `--json`
and pass it on stdin to `mechanic-game --sample --out second.zip` to rebuild
from its inputs. Jeeves recalculates the answer from installed rules.
The inspector checks the challenge, answer, reward, runtime and design identity.

For an offline story, extract the ZIP and open `index.html` in your browser.
The campaign option creates a separate version with eight choice routes and
a route guide. The original story remains available. The maze is optional.
Use `--trusted-local-operator` only for local actions you intend to authorize.

Choose **Rehearse the scenes** in the exported story to see the cast and
adjust the reading time, earliest start and actor break. The editor keeps
the quest order intact. It saves a timing JSON file and shows the exact
PowerShell command to check it against the installed story. On older
three-act projects, the guide or witness leads the first and last scenes.
The opposing character leads the middle one. These assignments leave the
original story and existing saves unchanged.

### Preview a world graph and its scene schedule

These commands print JSON without writing files. The Windows console
accepts the same arguments after `SkeletonOffline.exe` in place of
`python -m skeleton app`.

```sh
python -m skeleton app world-tools --trusted-local-operator --catalog
python -m skeleton app world-tools --trusted-local-operator --example studio_arena_fighting_glacial_fjord
python -m skeleton app scene-schedule --trusted-local-operator --project studio_arena_fighting_glacial_fjord --example
```

Review the example first. Run `world-tools` with its `graph` JSON as
`--graph` and its `catalog_digest` as `--expected-catalog`. For a rehearsal,
pass the example's `source_digest` and `session_digest` as `--expected-source`
and `--expected-session` and pipe the edited timing JSON to `--schedule -`.
The result includes the timeline in seconds when using the story editor.
Publishing and restoring private receipts through these commands requires
a POSIX filesystem with directory descriptor support. Use a fresh private
directory for each publication.

Run `python -m skeleton app workspace --help` to manage projects and reviewed
edits, `quest-director --help` to author quests, or `dragon-almanac --help`
to work with owner-scoped evidence. The existing model operators are available
under `jeeves-desktop`, `jeeves-native` and `laptop-runtime`. Their regular
model and state requirements still apply.

### Edit and replay game systems

```sh
python -m skeleton app editor list
python -m skeleton app editor template --editor sports
python -m skeleton app editor play --editor parkour --actions moves.json
python -m skeleton app editor upgrade --document previous.json
```

For the parkour example, put `["run"]` in `moves.json`. All 43 editors
support bounded local simulations. Maze and RPG use their reference layouts.
For a previous five-setting document from sports, parkour, procedural world,
voxel, ecosystem, NPC society or dialogue, review the proposed defaults.
Repeat with `--accept-defaults` to print the replacement document. Save it
under a new name and review dependent scenes and saves against its new checksum.
The command leaves your original project untouched.

### Trace source files and mirrors

From a Git checkout, run the following command after committing your changes.
The trace reads the committed tree and writes to `.machine/tracked-inventory`.
Use `--output` to choose another folder.

```sh
python -m skeleton app paths --require-trace skeleton/forge/mechanic_game.py --require-mirror skeleton/ai/forge/mechanic_game.py --explain skeleton/ai/forge/mechanic_game.py
```

`routes.json` shows the direct caller chain separately from the mapped source
chain. The mirror check requires a current Git file or tree pin, matching
content and mode, and a complete static route to the original. Use
`--require-implementation PATH` when either a direct route or this mirror
check is sufficient. Use `--require-facade PATH` for a declared compatibility
wrapper. It checks the source pin and a top-level import of the linked owner.
The wrapper still needs separate behavioral testing.

Add `--review-gaps` to write `review.jsonl`. Each row carries a Git blob ID.
Follow a mirror's `source` to the original. For unresolved originals, start
with `kind=root` and follow `dependencies` or inspect a whole `component`.
A cycle may have no root. An isolated file can still depend on linked code.
This second graph never supplies evidence for the strict checks. The trace
records declarations and imports. Confirm execution with a real workflow.

To follow an entire integration review across revisions, keep the original
inventory in a separate trusted folder. Run this in the new checkout.

```sh
python -m skeleton app paths --review-against ../previous-inventory --output ../current-inventory --require-integrated
```

Read `launch-review.jsonl` alongside `review.jsonl`. Each old path and each
new gap appears once. A path that vanished or changed role stays blocked.
The group column assigns shared dependencies to one nearest starting point
and includes exact pinned copies. For cycles the starting point is the first
path in lexical order. The original graph preserves other callers.
Python test and tool references are pointers for validation only. The command
checks the old review against its manifest digest but cannot authenticate
a manifest from an unknown source. Exit 2 leaves the report available when
gaps or trace issues remain. A clean trace alone cannot authorize a launch.

When maintaining a declared mirror, stage the reviewed source and copy first.
Run `python scripts/reconcile_ai_tree_source_pins.py --check --all-mappings`
to compare the index against all declared Git objects. After reviewing any
drift, use `--write --all-mappings` to refresh pins and review the manifest
diff before staging it. Refreshing a pin cannot fix a divergent copy.

### Use the local studio and inspection commands

Run `python -m skeleton app studio-tools --list` for game authoring, Dragon
lessons, captions, accessibility labels, story checkpoints and campaign
checks. Use `local-audit --list` for the Jeeves and inference diagnostics.
Use the tool name and `--help` to see individual requirements. Acknowledge
local control before the name to run the tool. Its own permission flags,
source checks and review steps still apply.

```sh
python -m skeleton app studio-tools captions --help
python -m skeleton app studio-tools --trusted-local-operator consoles summary
python -m skeleton app local-audit --trusted-local-operator events --input capture.jsonl
python -m skeleton app local-audit --trusted-local-operator laptop --catalog
python -m skeleton app local-audit --trusted-local-operator trust selftest
python -m skeleton app resource-check --sample-recovery --json
```

The console catalog describes declared profiles. It never downloads firmware or starts a core.
The events command checks a local JSONL capture with one v1 envelope per line.
It reports recovery signals and channel counts without printing payloads.
A filtered capture cannot establish that all events arrived.

The resource report samples local pressure and estimates background capacity.
Missing readings remain unknown. The report never changes worker limits.

### Check Jeeves before starting a model

In a Python installation run `python -m skeleton app model-lab guards` for
the request policy scenarios. Use `genesis` for policy vectors, `candidate`
or `supervised` for training inventories, and `qualification` for the benchmark
inventory. None of those defaults starts inference or trains weights. For
example, `python -m skeleton app model-lab qualification --help` explains the
native measurement inputs. Put `--trusted-local-operator` before the owner
for operator actions. Measurement requires a checkpoint and tokenizer pin.
Training requires separate candidate approval. A passing policy check gives
no model or reviewer release approval.

Use `python -m skeleton app ai-diagnostics --suite payloads` to check the
200 numbered handlers for the shared input validator, local tool responses
and desktop message limits without starting a worker.

Run `python -m skeleton app ai-diagnostics --suite preflight` to check 364
laptop scenarios and 240 trust rules and examples. It also verifies the
contents and limits of the 480-case native benchmark. Those 480 cases still
require a real model run. A zero exit status covers the requested local
checks only. Add `--require-qualified` to list the independent evidence
requirements and exit with status 3 while qualification remains unverified.
This read-only command cannot certify a release.

To check a proposed CPU configuration, save this example as `profile.json`.

```json
{
  "n_ctx": 2048,
  "max_new_tokens": 256,
  "threads": 2,
  "gpu_layers": 0,
  "capacity_slots": 1,
  "capacity_budget_bytes": 2147483648,
  "inference_ms": 90000
}
```

In Linux or WSL2, replace the example path with your existing state folder.

```sh
python -m skeleton app ai-diagnostics --check-profile --state-dir /absolute/state/folder --json < profile.json
```

With `--state-dir`, the report checks CPU affinity and quota, available
memory after the proposed budget and system reserve, and free disk space.
Omit it to validate the seven profile fields alone. These checks leave
settings unchanged. Model fit, GPU capacity and actual performance still
require separate verification.

## First install

**Tester release is not ready.** The default local AI provider requires trusted
guard components that the current Compose startup does not yet supply, so local
chat remains unavailable even after model provisioning. Full-profile Chroma
startup is blocked pending safe persistence recovery. The current revision has
not been qualified on the target Windows laptop.

Before any package or container installation, the read-only preload now checks the
source-bounded backend Python image, all three Docker COPY build contexts and
private context-exclusion rules. The Windows payload must retain
`Dockerfile.dockerignore` alongside `Dockerfile`. Missing or incompatible
build inputs fail before credentials are generated; do not remove the
preflight or bypass its failure.

Runtime doctor and `app check --runtime` also read `.env` through a bounded,
descriptor-checked path. A symlink, hardlink, named pipe, oversized file,
invalid encoding or replaced source fails closed with redacted remediation.
Do not delete a suspicious existing `.env` or reinitialize persistent Mongo
credentials to make diagnostics pass. Preserve the file for operator-led
recovery. Healthy service probes are not trained-model activation evidence.

Install **Git**, **Python 3.11+**, and **Docker Desktop or Docker Engine with Compose v2**.
Start Docker before running the installer. Host Node/Yarn are optional; the
container build supplies frontend dependencies. Initial dependency/image builds
need internet access and at least **6 GiB free** on the installation filesystem;
**12 GiB** is recommended for safe Docker build headroom. Models, compiler SDKs,
cores and firmware have separate setup.

### Linux and macOS

```bash
git clone https://github.com/Apeloff1/Skeleton.git
cd Skeleton
python3 -m venv .venv
source .venv/bin/activate
python scripts/install_app.py --production --start
python -m skeleton app doctor --live --studio --json
```

### Windows (native, no Docker)

To build and play games on Windows without Docker, run one command from a clone:

```powershell
scripts\windows\bootstrap.cmd -Start
scripts\windows\skeleton.cmd build "A small platformer about a fox on rainy rooftops"
scripts\windows\skeleton.cmd play
```

See [docs/install/windows-first-install.md](docs/install/windows-first-install.md) for what it installs, how to choose an AI provider and troubleshooting. The full studio web app still uses Docker Desktop (below).

### Windows with WSL 2

For the pinned local AI model, use an Ubuntu WSL 2 distribution on an Intel or
AMD Windows laptop. Install and start Docker Desktop with its WSL 2 backend,
then enable integration for that Ubuntu distribution in Docker Desktop. Install
WSL and Ubuntu from PowerShell if they are not already installed:

```powershell
wsl --install -d Ubuntu
```

Restart Windows if prompted, finish Ubuntu's first-run setup, and open Ubuntu.
Run the following **inside the Ubuntu shell**, keeping the checkout in its Linux
home directory rather than under `/mnt/c`. Install Git, Python 3 and the Python
venv package in Ubuntu first if they are missing; `docker compose version` must
work in that shell before installation:

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip nano
docker compose version
uname -m
cd ~
git clone https://github.com/Apeloff1/Skeleton.git
cd Skeleton
python3 -m venv .venv
source .venv/bin/activate
python scripts/install_app.py --production --start
python -m skeleton app doctor --live --studio --json
```

The `uname -m` result must be `x86_64` for the pinned Linux model/runtime below.
PR #4357 has been merged; a fresh clone uses the default branch. The hosted
Windows installer smoke test covered an earlier revision, not the current source
or an installation on your laptop. Check the [current readiness report](docs/ai/CONSUMER_READINESS_2026-10-31.md)
before using this path for a tester.

Open **http://localhost:3000/setup** first, then **http://localhost:3000/product**.
The production flag serves the built web app through Nginx. Later commands must
use the same Python environment. Docker Desktop forwards the published local
ports to the Windows browser. Native PowerShell installation and model preparation
remain separately unqualified; see the [Windows notes](docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md#windows-x64-and-wsl-2).

The installer installs Python dependencies, creates a private `.env`, and starts
the four application services. Preserve `.env` and Docker data volumes across
restarts. A healthy install starts **without AI weights**; configure a model before
expecting chat or autonomous studio decisions. Web capture also needs a signed-in
operator, explicit source rights and a bounded run grant.

### Set up the owner account

Public registration creates a viewer. To manage captures, build projects and
administer the studio, explicitly bootstrap your own account using a private
password file outside the repository:

```bash
python -m skeleton app setup --admin-email owner@example.com \
  --admin-password-file /absolute/private/owner-password.txt
python -m skeleton app up --production --no-build
```

Choose your own password: at least 16 characters, at most 72 UTF-8 bytes. On Unix,
restrict the file to `0600`. Do not commit the file or put the password in a command
argument. You can pass the same two account flags to the initial installer instead.
There is no shared administrator password or automatic first-user elevation.

### Enable AI

The pinned **Linux x86-64 glibc** CPU model/runtime can be prepared with the
commands below, but the default Compose startup currently lacks the trusted guard
bootstrap needed to activate local inference. Provisioning alone will not make
local chat available. Windows users run these commands in the Ubuntu shell:

```bash
python scripts/provision_local_ai.py --target linux-x86_64-glibc \
  --download --context-size 12288 --output ./data/local-ai
```

```dotenv
AI_PROVIDER=local
AI_LOCAL_MODEL_PATH=
AI_LOCAL_MODEL_CATALOG_PATH=
AI_LOCAL_DEPLOYMENT_PATH=/app/local-ai/deployment.json
SKELETON_LOCAL_MODEL_DIR=./data/local-ai
```

```bash
python -m skeleton app up --production --no-build
python -m skeleton app doctor --live --studio --json
```

This explicitly acquires about 657 MB of pinned artifacts. The script's default
context remains 8,192 tokens; the larger studio example requests 12,288. Context
and inference remain subject to actual model/host capacity. Existing installations
are verified and never silently reconfigured. Other CPU/OS targets need a compatible
runtime; preparing Linux files on another host does not prove native execution.
Hosted providers and already installed GGUF models are alternatives. Follow the
[complete AI and crawler setup](docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md) for activation,
platform details, offline inputs and private configuration.

An optional [local coding profile](docs/ai/LOCAL_CODING_PROFILE.md) pins the
official Qwen2.5-Coder-1.5B Q4 model and can reuse an existing verified runtime.
Activation is explicit and preserves the original chat model directory. Model
availability and valid output formatting do not establish generated-game quality.

## Use the studio

| Task | Open | What it does |
| --- | --- | --- |
| First-run readiness | `/setup` | Distinguishes service health, configured AI and optional native dependencies. |
| Application hub | `/product` | Opens Studio, Jeeves, crawler and operations surfaces. |
| AI conversation | `/jeeves-chat` | Durable chat through the configured canonical engine. |
| Game creation and learning | `/game-learning` | Edit original worlds, observe human/AI play, run bounded learning and prepare exports. |
| Dragon web capture | `/crawler` | Capture authorized pages, inspect source text, review references and withdraw/erase sources. |

From **Product → Studio → Game learning studio**, create or select a project.
Original-world completion tracks saved edits, positive simulation, measured review,
a compiled desktop package, and source/package export preparation. The console
editor reports approved cores, content and toolchain readiness separately.

Enable **Review and refine** in chat for a bounded plan, one to three draft candidates, critique and
refinement workflow. The stages share the original request, source snapshot,
deadline and resource allowance. Live progress and final details show actual
provider receipts and model identities. Configure roles and recovery using the
[cooperative AI guide](docs/ai/COOPERATIVE_AI_EXECUTION.md).

AI reviews remain advisory. Source changes invalidate old reviews; a high model
score cannot substitute for execution evidence or grant release approval.

Expand the AI conversation status bar to open **Runtime optimization**. It shows
observed local pressure, admission capacity, numeric outcome learning and idle
maintenance. Administrators can change versioned policies and trim/clear derived
caches or drain/resume admission. Serving and maintenance controls affect the host;
learning is tenant scoped. See the [runtime operator setup](docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md#adaptive-runtime-and-maintenance)
for defaults, persistence and conflict recovery. These controls do not implicitly
offload to external providers or train/promote transformer weights.
The separate **Replay adaptation** switch starts off and permits bounded idle
updates to the operational predictor from recorded numeric outcomes.
An optional digest-pinned local catalog supports up to eight configured models;
the panel shows each model's own capacity, tenant fairness and pressure. Learner
inspection adds prequential drift, confidence and last-healthy rollback state.
Administrators can export/import a bounded numeric checkpoint or reset/restore a
partition using exact tenant/model identity and policy plus learner-version checks.
Checkpoint download and import preserve the original JSON text, including numeric
spellings, so the server can verify the original integrity digests.
The [local configuration helper](docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md#configure-existing-weights-for-compose)
now accepts artifacts, GGUF deployments and catalogs, prepares read-only container
bindings, supplies required startup secrets and supports explicit administrator
bootstrap. Runtime status reports model draining, bounded restart recovery,
learner retention and failed-maintenance retry eligibility.
Local identity/token preparation shares admitted worker capacity with generation.
Shutdown retains native workers, lifecycle leases and finalization dependencies
until drain is established. Reconnect inspects existing chat work; ambiguous
requests keep their identity and explicit Stop intent. Setup shows database health
before sign-in and clears account-specific observations when the account changes.
See [failure recovery and artifact operations](docs/ai/AI_FOUNDATIONS_AND_RECOVERY.md)
for partial expansion/package results, interrupted cleanup and uncertain remote
submissions. The [installed verification report](docs/ai/CONSUMER_READINESS_2026-10-28.md)
records finite recovery observations and remaining reliability limits.
The advanced policy form uses the server's actual editable fields and installed
capacity limits. Administrators can also preview and download bounded pages of
retained numeric learning data, and reset an eligible maintenance circuit against
its exact failure, source and generation. Neither action starts training work.

Studio goals can opt into [measured quality refinement](docs/ai/STUDIO_MEASURED_QUALITY.md):
pin a baseline review, edit the original source, compare a candidate under the
same simulation protocol, and restore the baseline source when a candidate
regresses. Lessons retain their source and review references for compatible
future work. Continuation uses the existing finite grant.
Adaptive advice keeps numeric memory **Only this goal** by default. **Remember
compatible goals** requires both goals to opt in and preserve exact scoped review
identities; **Start a new shared history** creates a fresh epoch after its verified
baseline. These are bounded numeric lessons, not permission to reuse source text
or promote model weights.
The optional **Learn numeric control suggestions during this goal** setting adds
a bounded predictor for compatible numeric edits from matched review outcomes.
Its suggestions remain subject to the same source, review and restoration gates.
Outstanding play/review/editor receipts reconcile even after dispatch budgets are
used. Eligible measured regressions expose an explicit **Restore incumbent** action
through the existing source/editor gates, without needing another model response.
Continuation can process up to four serial decisions per bounded request, within
the original goal allowance. Explicit **Refresh source** re-pins a manually edited
project after outstanding work has settled. Matched candidate feedback retains
rejected and restored rounds for the next planning decision.

The crawler source library supports individual withdrawal and capture-age limits.
Jeeves excludes withdrawn, expired and stale captures; changing source policy
invalidates old reference pins until the source is reviewed again.

**Workflow templates** now stage bounded settings in chat, studio goal creation
and Dragon capture forms. They preserve your content and permissions and require
ordinary submission before work starts. Runtime inspection adds activated local
limits, scoped learner explanations and maintenance scheduling blockers. See
[AI workflow foundations and recovery](docs/ai/AI_FOUNDATIONS_AND_RECOVERY.md).

See [crawler, builder and training operations](docs/ai/STUDIO_CRAWLER_BUILDER_TRAINING.md)
and [native prerequisites](docs/ai/STUDIO_INSTALLATION_AND_NATIVE_READINESS.md).
The [creation capability index](docs/creation/CAPABILITY_INDEX.md) covers design
helpers and optional reference corpora; planning templates do not execute a game.

## Restart, diagnose and recover

```bash
python -m skeleton app status --live
python -m skeleton app logs
python -m skeleton app up --production --no-build
python -m skeleton app doctor --live --studio --json
```

`--no-build` is for restarting existing images. After updating application source,
run `python -m skeleton app up --production` to rebuild changed services. Use
`--hot` for frontend/source development instead of the production profile.

Change occupied ports in private `.env` before rebuilding:

```dotenv
FRONTEND_PORT=3000
BACKEND_PORT=8001
SKELETON_PORT=8010
```

Both production browser build arguments and development environment defaults
follow these published ports. Explicit `EXPO_PUBLIC_*` URLs override them; use
browser-reachable HTTPS endpoints for a remote deployment. Keep engine/provider
credentials out of public frontend variables.

Back up the private `.env` and durable state using the documented recovery owner.
Do not delete Docker volumes, replace live SQLite files, or rotate secrets as a
routine repair. The [assembly guide](docs/APP_ASSEMBLY.md) describes operating modes,
service readiness and recovery boundaries.

## Current capability boundaries

- The studio supports bounded original-world editing, human/AI reference play,
  policy training and source export. AI-generated HTML needs actual browser
  verification; model scores cannot certify playability. Desktop packages are
  browser-rendered launchers; cross-compilation does not prove execution on every OS.
- Native emulation and builds require approved cores, suitable content/firmware,
  compiler SDKs and the sandbox. The default Alpine backend does not make every
  host native tool executable. The verification VM has no approved native console
  core; inventory entries do not establish emulation accuracy.
- Learning updates game policies and records compatible lessons. It does not
  automatically change Jeeves's transformer weights or guarantee creative quality.
- Compressed design corpora are optional reference text, not measured gameplay
  evidence or automatically admitted training data. Their manifests preserve hashes.
- Docker service health, AI availability, native target readiness and production
  acceptance are separate states. This repository does not certify every console,
  arbitrary-ROM semantic understanding, or superiority over commercial games.
- Adaptive serving, operational learning and maintenance remain an implementation
  candidate. The current installation pass runs automated tests and real workflows;
  [installation evidence and release blockers](docs/ai/CONSUMER_READINESS_2026-10-28.md)
  distinguish verified behavior from consumer and enterprise qualification.

Exact historical observations are in the
[creation qualification](docs/ai/STUDIO_CREATION_QUALIFICATION_2026-10-15.md).
Canonical ownership and architecture are mapped in the
[Repository Atlas](docs/architecture/REPOSITORY_ATLAS.md),
[integration guide](docs/architecture/REPOSITORY_INTEGRATION.md), and
[AI construction manual](docs/AI_APP_CONSTRUCTION_MANUAL.md).

### Standalone local AI

Use a locally installed trained GGUF model and llama.cpp CLI without Docker or
hosted-provider credentials. Prepare the pinned configuration once:

```bash
python -m skeleton app prepare-local-model \
  --executable /path/to/llama-cli --model /path/to/model.gguf \
  --output ./local-model.json

# Durable terminal chat:
python -m skeleton app chat --gguf-deployment ./local-model.json --interactive

# One reviewed local turn. Stages share the output budget; critique is advisory:
python -m skeleton app chat --gguf-deployment ./local-model.json \
  --message "Explain the constraint in the local notes." \
  --max-output-tokens 256 --review-rounds 1

# Browser workspace on this computer. Review and refine is a composer checkbox:
python -m skeleton app serve-local-ai --gguf-deployment ./local-model.json \
  --token-file ./local-ai.secret --open-browser
```

Paste the token from the new private file into the browser workspace. Conversations,
references, cancellation and retry controls use the local model and SQLite store.
The desktop **Local AI** window also has **Set up GGUF…**. Native checkpoints remain
supported. Model preparation pins files; useful responses still require trained
weights and a compatible installed runtime.

See [offline AI operations](docs/ai/OFFLINE_NATIVE_CHAT.md) for limits, backups,
API routes, terminal commands and recovery behavior.

### Windows installer

Windows users can install the assembled application through a normal per-user
Setup wizard. The CI artifact is named `Skeleton-Setup-<version>-windows-x64.exe`.
It installs `Skeleton.exe`, Start Menu shortcuts, optional desktop shortcut,
repair controls, and an uninstaller.

To build the installer on Windows:

```powershell
pwsh ./scripts/windows/build_installer.ps1
```

The installed launcher contains its own Python runtime. Docker Desktop with the
Docker Compose plugin remains required to build and run the application services.

## Architecture

12-phase boot protocol (`skeleton/bootstrap/genesis.py`, `BOOT_PHASES`):
1. **foundation** — MerkleDAG, EventJournal (journaled bus), ReplayEngine, CapabilityKernel, Membrane, TemporalLattice
2. **kernel** — InvariantLattice, EntropyPool, VectorClock
3. **memory** — RAG, CAG, MAG, Trinity, RepetitionScheduler, DreamEngine, DriftDetector, DifferentialPrivacy
4. **intelligence** — Orchestrator, AdaptiveLearner
5. **swarm** — SwarmMesh, PheromoneField, StigmergicRouter, HiveMind, Negotiator, Platoons, Coordinator, MeshBridge
6. **resilience** — ResilienceFortress, CanaryRegistry, ChaosHarness
7. **interface** — AnomalyDetector, ProvenanceLedger, Reranker, Ranker, QuadRetriever
8. **forge** — universal Forge
9. **galaxy** — GalaxyNode, transport, consensus, election, fleet, Byzantine engine, KAG sync
10. **contexts** — ContextFabric, ResponseCycle, CausalEngine
11. **support** — SupportFabric + Overseer engines V1/V2/V3/V3.5 (ticked inline)
12. **cortex** — JeevesCortex + Jeeves alias (observes the whole bus)

Each phase is timed; one summary line is logged per boot against the budget in
[`docs/engineering/PERFORMANCE_BUDGETS.md`](docs/engineering/PERFORMANCE_BUDGETS.md)
(warn above 2.0 s, error above 5.0 s; override with `SKL_BOOT_BUDGET_MS` /
`SKL_BOOT_CRITICAL_MS`).

## Artifact plane

- Track E root-test archive: `tests/legacy_root/`
- SEVEN_BY series archive: [`docs/archive/seven_by/`](docs/archive/seven_by/)
- Policy: [`docs/ARTIFACT_PLANE.md`](docs/ARTIFACT_PLANE.md)

## Builder plane

Autonomous feature work uses a deterministic Builder Plane between Secretary
admission and the bounded feature worker. Maintainer-approved issue authority
is compiled into a digest-sealed build manifest with exact snapshot/execution
custody, an ordered build DAG, proposal budgets, acceptance criteria, and
publication evidence. The plane is data-only: it does not add token
permissions, executable model output, or merge authority.

See [`docs/BUILDER_PLANE.md`](docs/BUILDER_PLANE.md) for the complete
authority, lifecycle, failure, and CI contract.

## Subsystems

| Package | Purpose |
|---------|---------|
| `skeleton.kernel` | Core primitives and error types |
| `skeleton.memory` | Multi-plane retrieval and storage |
| `skeleton.intelligence` | Reasoning and adaptive learning |
| `skeleton.automation.swarm` | Multi-agent coordination |
| `skeleton.forge` | Blueprint-based system composition |
| `skeleton.resilience` | Security and fault tolerance |
| `skeleton.observability` | Metrics and anomaly detection |
| `skeleton.api` | REST API surface |
| `skeleton.cortex` | Observability hub |
| `skeleton.developer` | Developer CLI and scaffolding |
| `skeleton.deploy` | Deployment harness |
| `skeleton.testing` | Test framework |
| `skeleton.organism` | Runtime state and feature flags |
| `skeleton.forge.pipelines` | High-level task pipelines |
| `skeleton.vault` | Access control and encryption |
| `skeleton.retrieval` | Search and fusion |
| `skeleton.automation.agents` | Agent coordination |
| `skeleton.context` | Questionnaire and intake |
| `skeleton.config` | Layered configuration |
| `skeleton.simulation.content` | Reusable domain knowledge packs |
| `skeleton.learning.school` | Curriculum, assessment, and learner state |
| `skeleton.distributed` | Galaxy, mesh, and network coordination |
| `skeleton.knowledge.graphs` | Graph and reasoning primitives |
| `skeleton.provenance.chronicle` | Evidence and tamper-evident history |
| `skeleton.tools.integrations` | Connectors and authenticated webhooks |
| `skeleton.research.social` | Research evidence intake |

## Lorebuffa AI Domain Pack

The Skeleton AI now has a domain adapter for the AI-relevant work developed in Lorebuffa. It keeps the generic engine clean while importing the useful world-model concepts: NPC personas, faction context, schedules, voice styles, reputation-aware dialogue choices, and quest objective patterns.

```python
from skeleton.forge.pipelines.lorebuffa_npc import LorebuffaNpcPipeline

npc = LorebuffaNpcPipeline().run(
    "A veteran fisherman who hides a dangerous secret.",
    npc="barnacle_bill",
    dialogue_beats=4,
)
```

The adapter reuses Skeleton's existing NPC verification and repair path instead of bypassing the control plane. Lorebuffa's game transport/UI/backend persistence code is intentionally not pulled into Skeleton's AI core.

## Optional Java accelerators

Skeleton remains Python-first, with opt-in Java 21 kernels for large observability/statistical batches, dense VectorStore top-K scoring, and finite-AABB physics broad phase. Small workloads and all accelerator failures stay on the existing Python paths.

See `docs/java-accelerators.md` for enablement, bounds, failure semantics, deterministic parity rules, and the crossover benchmark.

## ARM64 / Ubuntu

Skeleton is validated on native Ubuntu ARM64 (`aarch64`) in CI. The Python job installs the repository package from its declared metadata so the ARM run exercises the same runtime dependency contract as supported hosts. The Docker runtime paths use pinned multi-platform base images, and the ARM64 CI job compiles the full Skeleton package, runs focused regression tests, and builds all three application images natively.

For ARM64 hosts, use Docker/Compose normally; Docker selects the ARM64 variant of the pinned multi-platform base images. To explicitly build the ARM64 targets:

```bash
docker buildx build --platform linux/arm64 -t skeleton:arm64 .
docker buildx build --platform linux/arm64 -f backend/Dockerfile --target production -t skeleton-backend:arm64 .
docker buildx build --platform linux/arm64 -f frontend/Dockerfile --target production -t skeleton-frontend:arm64 frontend
```

The ARM64 workflow is intentionally separate from the main x86 CI so ARM-native compatibility failures are visible without making every general-purpose test job depend on emulation.

## Developer CLI

```bash
skeleton dev scaffold <name>    # Create project from template
skeleton dev wizard             # Interactive project builder
skeleton dev health             # System health dashboard
skeleton dev visualize          # Blueprint visualization
skeleton dev extension <name>   # Generate subsystem boilerplate
skeleton dev docs <topic>       # Show documentation
```

## API Endpoints

- `GET /api/v1/health` — Health check
- `GET /api/v1/genesis` — Boot report
- `POST /api/v1/retrieval/query` — Multi-plane search
- `POST /api/v1/forge/blueprint` — Create blueprint (HMAC sealed)
- `POST /api/v1/forge/materialise` — Materialize blueprint (HMAC sealed)
- `POST /api/v1/pipeline/npc` — Generate NPC
- `POST /api/v1/pipeline/game-logic` — Design game mechanics
- `POST /api/v1/pipeline/animation` — Create animation spec

## Configuration

Layered (lowest → highest priority):
1. Built-in defaults
2. `config/settings.yaml`
3. `~/.skeleton/config.yaml`
4. `SKELETON_*` environment variables
5. Runtime overrides

## License

MIT

## First-install verification

Run the readiness check before installing:

```bash
python3 scripts/first_install_check.py
```

If the check passes, proceed with:

```bash
cp .env.example .env
# Edit .env with required values
pip install -e .
```

