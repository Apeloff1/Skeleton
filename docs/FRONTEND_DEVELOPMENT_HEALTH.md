# Development frontend container health

The Expo development image probes its own HTTP listener on loopback port 3000.
HTTP 200 with HTML headers is required within five seconds. Redirects, errors,
wrong media types, connection failures and timeouts fail closed. The probe
does not use an HTTP proxy or depend on MongoDB, backend or Skeleton.
The production nginx image retains its existing independent health check.

Run the focused regression from the repository root:
`node --test frontend/scripts/test-container-web-health.cjs`.

On an isolated test installation with valid local Compose configuration:
```sh
docker compose build frontend
docker compose up -d --no-deps frontend
docker inspect --format '{{json .State.Health}}' tutolage-frontend
docker compose stop frontend
docker compose start frontend
docker inspect --format '{{json .State.Health}}' tutolage-frontend
```
Wait for health convergence after startup. Verify the setup page in a browser
while APIs are unavailable. Health measures HTTP availability, not browser
hydration, backend readiness, inference readiness or recovery of durable data.
Docker does not automatically restart a container solely because it is unhealthy.
Do not recreate Chroma or remove volumes; existing migration holds remain.
