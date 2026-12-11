# Frontend OCI capability fence

The default Compose frontend drops all Linux capabilities and prevents privilege escalation. Both development Expo (3000) and production nginx (8080) use unprivileged ports. The setup UI remains independent of API readiness. This does not establish a non-root development process or a read-only filesystem.

## Qualification

Run `python -m pytest tests/test_frontend_compose_capability_fence.py` from the repository root.

On an isolated qualification host with initialized local configuration and cached dependencies, run `docker compose config --quiet`, then `docker compose up -d --build --no-deps frontend`. Verify the setup page loads while the API is unavailable. Inspect `docker compose exec -T frontend cat /proc/1/status`: CapEff and CapBnd must be zero and NoNewPrivs must be 1. Repeat with FRONTEND_BUILD_TARGET=production and FRONTEND_CONTAINER_PORT=8080, verifying /healthz and /setup. Record exact commit, image digest, Docker version and exit statuses. Do not print resolved Compose secrets.

Stop only the frontend using `docker compose stop frontend`; restart it and verify setup again. Do not recreate database containers, remove volumes or change migration state. If startup fails, preserve logs and revert only the frontend configuration through review. No database recovery or release qualification is implied by this test.
