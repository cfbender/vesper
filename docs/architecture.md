# Vesper architecture and contracts

Vesper is one Blood daemon serving a Blood WebAssembly dashboard, with an optional Blood desktop client. Rust and React are no longer part of the runtime or build. SQLite stores operational history, incidents, acknowledgements, silences, audit events and notification delivery state. YAML is the only configuration authority.

> [!WARNING]
> The Blood store is not compatible with the former Rust store. `serve` opens `vesper-native.db` and refuses a fresh start alongside `vesper.db`. Upgrades require the [offline migration and rollback procedure](../native/MIGRATION.md); renaming the old database is not conversion.

## Source ownership

- `native/main.blood` selects CLI commands. `serve.blood` configures the management listener, data paths and optional discovery loop. The locally built executable is `native/native`; the container installs it as `vesper`.
- `native/config.blood`, `loader.blood`, `editor*.blood` and `secrets.blood` assemble and validate YAML, track provenance and revisions, apply safe edits and resolve secret references. See the [configuration reference](configuration.md).
- `native/probes.blood`, `probe_net.blood` and `resolver.blood` run bounded HTTP(S) and TCP checks under the network policy. `push.blood` handles authenticated heartbeats.
- `native/engine.blood`, `daemon.blood`, `incidents.blood`, `store.blood` and `stats.blood` own scheduling, state transitions, persistence and reports. Writes are serialized; network work does not hold the application's state lock. Due checks within a service run in order; `network.max_concurrent` bounds concurrently running services.
- `native/notify*.blood`, `providers_*.blood`, `delivery*.blood` and `smtp.blood` describe providers, build requests and track per-destination delivery state. Small C adapters supply system OpenSSL, image codecs and address resolution.
- `native/management.blood`, `web_*.blood`, `proxy.blood` and `icons*.blood` implement the web API, browser protections, uploads and static assets. `discover*.blood` owns optional [Docker discovery](discovery.md), writing ordinary YAML rather than database overrides.
- `native/client.blood` and the desktop UI modules consume the loopback-only `/native/v1` API. Those routes are disabled in proxy mode. See [native operation](../native/README.md).
- `wasm/*.blood` owns web routes, rendering, statistics, settings and editor state. `wasm/host.js`, `bridge.js` and `editor.js` adapt browser events, DOM updates and HTTP effects. No React runtime or TypeScript build is involved.

## Build and static assets

`wasm/build.sh` compiles and packages the complete dashboard into `wasm/dist`, including local styles, icons and the Wasm module. It does not require npm. `npm ci --prefix wasm` installs browser-test dependencies only. See the [dashboard guide](../wasm/README.md) for tests and benchmarks.

The root `Dockerfile` is the Blood build formerly kept under `native/`. Its default runtime includes the native executable, shared libraries and dashboard. It retains a `tests` target for the daemon/integration suites and a separate Python-only `migration` target for offline conversion. The source-tree default for `VESPER_STATIC_DIR` is `wasm/dist`; the container sets its own packaged asset path.

## Configuration and monitoring

Machine, service and check IDs are stable path segments containing ASCII letters, digits, hyphens and underscores. Full service IDs are `machine/service`; check IDs are `machine/service/check`. API dates are RFC3339 UTC; the browser displays local time. Secrets remain references in API responses and exports.

The loader rejects duplicate keys, symlinked children, path escapes and inline/child collisions, with bounded size and depth. Editor saves require the current revision, preserve unrelated YAML and reject unsafe or comment-dropping changes. Each file replacement is atomic; a save spanning files is not transactional. Invalid reloads leave the last valid configuration running.

Active defaults are a 30-second interval, 5-second timeout, three failures to Down and two passes to recover. Checks do not overlap. One service incident aggregates its checks; enabled checks must be fresh and healthy to recover. A missed push cadence plus grace opens an incident without fabricating a sample. Restarts preserve confirmed incidents and delivery state but restart consecutive threshold counts and scheduling. Pause stops checks; acknowledgement records awareness; silences and maintenance suppress notifications, not execution. Dependency correlation groups alerts, not proven root causes.

Per check, the store retains 500 raw samples, 400 days of hourly rollups and 200 state changes. Notifications have independent durable state per destination, including retries, rate limits and rejections. Recoveries go only to recipients that received the outage. API acceptance is not a read receipt, and ambiguous network failures can duplicate delivery.

Probes resolve and check actual destination addresses before connecting, including redirects. The allowlist is deny-by-default; loopback, link-local and cloud metadata remain blocked in deployment mode. TLS verification stays on, with optional private CA trust. Notification providers may reach public addresses; private destinations require the allowlist. See the full [security contract](security.md).

## HTTP API

There are no built-in accounts or sessions. Without external authentication, every client admitted through the trusted reverse proxy is an administrator. HTTPS, trusted peers and Origin/CSRF checks remain required; CSRF is not authentication. Protect every management route and static asset at the proxy. `/healthz` reports liveness without inventory. Only the exact POST heartbeat route may bypass interactive proxy authentication.

Principal web endpoints:

- `GET /api/snapshot`: inventory, live readings, incidents and delivery summaries.
- `GET /api/config`: configuration, revision, provenance and writability, with secret references rather than values.
- `GET /api/csrf`: process-local CSRF token. Management mutations require `X-Vesper-CSRF` and the exact configured Origin.
- `POST /api/config/reload`: reload valid YAML while retaining the last valid configuration on error.
- `PUT /api/services/:machine/:service` and `PUT /api/machines/:machine`: revision-checked YAML saves.
- `POST /api/draft/test`: policy-controlled draft probes without changing incident history.
- `GET /api/checks/:machine/:service/:check/stats`: uptime windows, hourly latency and state changes. Push checks have no latency.
- `POST /api/services/:machine/:service/recheck`, `POST /api/services/:machine/:service/silence` and `POST /api/incidents/:id/acknowledge`: queued monitoring actions.
- `GET /api/notifications/kinds` and `POST /api/notifications/:channel/test`: provider schemas and explicit real test delivery.
- `GET /api/icons` and `POST /api/icons`: local catalog and bounded PNG/JPEG/WebP uploads, re-encoded as PNG. User SVG is rejected.
- `POST /api/heartbeat/:machine/:service/:check`: per-check bearer authentication and JSON `{healthy: boolean}`. Tokens never belong in URLs. Invalid tokens and unknown checks reveal no inventory. Success follows the SQLite commit; retry a 503.

## Web navigation and editor

The sole dashboard is served at `/`. The existing host reads `location.hash` and listens for `hashchange`; routes are **hash routes**, not server-side pages:

- `/#/` (overview)
- `/#/machines/:machine`
- `/#/services/:machine/:service`
- `/#/services/new` (optionally `?machine=:machine` inside the hash)
- `/#/services/:machine/:service/edit`
- `/#/incidents`, `/#/incidents/:id` (list filters use `?filter=all` or `?filter=resolved` inside the hash)
- `/#/settings`

`/wasm/` remains a compatibility entry point to this same application, with the same hash routes and API. It is not a second UI. Preserve the daemon's Wasm-compatible Content Security Policy at the proxy.

Polling preserves open drafts, focus and form values. A disconnect keeps the last snapshot visible but disables monitoring actions; it does not mark endpoints Down. Chart selections survive navigation. Wasm owns drafts, validation, probe results and revision handling; JavaScript executes browser requests, uploads, clipboard writes and downloads. Conflicts require comparing the latest service and keeping or discarding edits. Creating a machine and its first service is two writes; a failed second write leaves the machine available for retry.

Read-only configuration hides editor entry points rather than creating database overrides. Monitored bodies are never rendered as HTML. Local assets, keyboard focus, touch targets, reduced motion and narrow-screen overflow are covered by the dashboard tests.
