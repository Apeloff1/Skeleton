# Compose application process supervision

The engine, backend and frontend use Compose runtime init to forward signals
to their immediate application process and reap adopted orphan children.
This is particularly relevant to local inference subprocesses, Uvicorn reload
workers and the Expo development launcher. It does not guarantee that every
descendant receives SIGTERM or that application shutdown flushes durable state.

Database entrypoints, volumes, image digests, privilege settings and the
independent frontend diagnostic path remain unchanged.

## Qualification

Run the following against an isolated disposable test deployment with valid
test-only configuration, not an existing installation:

1. Run `python -m pytest -q tests/test_compose_init_supervision.py`.
2. Run `docker compose config --quiet` with the test environment.
3. Start the default stack and verify API health and frontend diagnostics.
4. Inspect each application container using
   `docker inspect --format '{{.HostConfig.Init}}' CONTAINER`; expect true.
5. In the engine container, launch a short-lived orphan using
   `docker compose exec -T skeleton python -c 'import subprocess; subprocess.Popen(["sleep","1"])'`.
   After it exits, inspect the container process table with
   `docker compose top skeleton`; verify no persistent zombie remains.
6. During a controlled local inference request, stop the engine using
   `docker compose stop skeleton`. Capture shutdown logs, exit status,
   elapsed time, and whether the request was cancelled or completed.
   Exit 137 or forced termination is a qualification failure, not success.
7. Start the engine again, verify health, and compare durable test records
   against the pre-stop snapshot. Repeat for backend and frontend with their
   respective active workloads.

Record Docker/Compose versions, platform, commit SHA, logs and before/after
record identifiers. Do not log credentials. No physical runtime evidence is
claimed by the configuration change alone.

Never use volume deletion, pruning, or Chroma recreation to qualify this
change on an existing installation. Preserve the existing Chroma export,
verification and restore hold. Standalone docker run deployments need their
own --init setting and independent shutdown qualification.
