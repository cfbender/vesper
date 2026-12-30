# Vesper in Blood

The Blood daemon is Vesper's server and owns monitoring and incident state. Use the Blood desktop client, the Blood WebAssembly dashboard, or both. The daemon and desktop do not require Node or a browser. The web dashboard builds with Blood, not React. Small C adapters provide system image codecs, OpenSSL and address resolution.

> [!WARNING]
> **Rust installations require an offline database conversion before upgrading.** The published image now runs Blood; it does not open or migrate `vesper.db` automatically. Keep the old image and original database for rollback and follow [MIGRATION.md](MIGRATION.md). Never rename a Rust database to `vesper-native.db` or pass it to `daemon` or `check`.

The native daemon uses system OpenSSL 3 for outbound TLS, SHA-256, provider HMAC signatures and token comparisons. [Blood 0.0.28](https://github.com/anomalyco/blood/tree/v0.0.28) is pre-alpha and its ownership checker has known gaps. Test your configuration and notification destinations in isolation before cutover. CI uses local fixtures, not live provider accounts.

Use a separate database and trusted configuration. `serve` uses `vesper-native.db` and refuses a fresh start alongside `vesper.db`. Follow the [offline migration and rollback guide](MIGRATION.md) to import Rust history. Never pass a Rust database to the explicit `daemon` or `check` commands. Copy the YAML before trying edits and remove real notification channels to avoid duplicate alerts.

## Build the Linux amd64 containers

Run from the repository root with Docker BuildKit. The default target includes the web build, the native executable and its shared libraries. Only the separate offline converter and test harness need Python.

```sh
docker build --target tests -t vesper:blood-tests .
docker run --rm vesper:blood-tests
docker build --target migration -t vesper:migrate .
docker build -t vesper:blood .
deploy/smoke-test.sh vesper:blood
```

The root `Dockerfile`, promoted from the former native Dockerfile, builds the published Blood runtime with the Wasm dashboard. Its `tests` and `migration` targets remain available. For an isolated trial, use a separate copy of the [Compose deployment](../deploy/compose.yaml) with `VESPER_IMAGE=vesper:blood`, fresh data and a private authenticated proxy. The same UID 10001, mounts, health check and network restrictions apply. Do not run two copies with the same Compose project, container name or proxy routes.

## TLS and credentials

HTTPS probes, HTTPS provider calls, implicit SMTP TLS and STARTTLS require TLS 1.2 or newer. Vesper connects to a policy-approved address, sends SNI for DNS names and checks the certificate's DNS or IP subject alternative name against the original target. Every redirect gets a new address check. Certificate failures never trigger plaintext fallback. The management listener still needs a TLS-terminating, authenticating proxy.

OpenSSL uses the system CA store. To add a private CA, set `network.private_ca_file` to a filename in `VESPER_SECRETS_DIR`. Use a PEM certificate bundle without keys (64 KiB maximum). The extra trust applies to both checks and notification providers. Keep the directory read-only. Use `security: starttls` or `security: tls` for SMTP credentials. `security: none` is only for an explicitly trusted, unauthenticated relay.

Rebuild the image with `--pull --no-cache` for Debian security updates. Before switching traffic, run the container smoke test, check actual certificates, test notifications with a dedicated recipient, and rehearse rollback using a database backup. Keep external alerts disabled on the second daemon while comparing results.

## Build on Linux x86-64

Use [Blood v0.0.28](https://github.com/anomalyco/blood/releases/tag/v0.0.28) with the matching `std-store` beside the executable. `package.lock` pins dependencies to that release. Install Clang 19, LLD, a Vulkan driver and the [Blood UI dependencies](https://github.com/anomalyco/blood/tree/v0.0.28/pkg/ui). On Debian 13:

```sh
sudo apt install clang-19 clang lld libwayland-dev libxcb1-dev libxcb-randr0-dev \
  libxkbcommon-dev libfreetype-dev libharfbuzz-dev libfontconfig-dev mesa-vulkan-drivers \
  libjpeg-dev libpng-dev libwebp-dev libssl-dev openssl ca-certificates
```

Install `include/webgpu` and `lib/libwgpu_native.so` from [wgpu-native v29.0.1.1](https://github.com/gfx-rs/wgpu-native/releases/tag/v29.0.1.1) under `/usr/local/include` and `/usr/local/lib` respectively. Run `sudo ldconfig` after installation.

From `native/`, build the dashboard before running the API tests:

```sh
../wasm/build.sh
blood pkg fetch
blood check
blood test --release
blood build -o native
./native validate ../examples/config
python3 tls_smoke.py
python3 smoke.py
python3 api_smoke.py
python3 discover_smoke.py ./native
python3 ../scripts/test_e2e.py ./native
```

The Python tests use disposable fixtures and independently read SQLite. They cover blocked probes, scheduling, restarts, SMTP, webhooks, push deadlines, audit history, proxy peers, uploads, configuration changes and Docker discovery. They do not contact live providers. The retained end-to-end suite runs against `native/native` and needs a private, non-loopback LAN address on the test host. Set `VESPER_TEST_LAN_IPV4` to select that interface if the default route uses a link-local address. From the repository root, also run `python3 native/migration_smoke.py` to check the offline converter.

## Keep monitoring when the window closes

Start `python3 smoke.py --serve` for the local demo targets, then run these commands in separate terminals:

```sh
./native daemon demo.yaml demo.db 18769 --local --smtp-demo 18766
./native client 18769
```

The daemon owns the configuration, scheduler, notifications and database. It runs in the foreground without opening a window. Only the daemon needs access to the targets. The client polls the daemon in a background task every half second. Switching services or checks uses the last snapshot locally. Close the window with Escape and reopen it later, or start multiple clients. If the daemon stops, the client labels cached results as offline, hides write controls and reconnects automatically. A stopped daemon cannot collect samples.

The daemon listens only on `127.0.0.1`. **Any local process can read targets and issue commands.** Use a trusted host. For a remote daemon use an SSH tunnel with matching ports (`ssh -N -L 127.0.0.1:18769:127.0.0.1:18769 user@host`) and run the client locally. Do not expose or reverse proxy this unauthenticated API. `--local` controls which addresses may be probed, not the API listener.

`GET /healthz` reports listener liveness. `GET /native/v1/snapshot` returns services, their latest readings and busy flags in configuration order. The desktop API uses its own schema, separate from the web dashboard's `/api` endpoints. For example:

```sh
curl http://127.0.0.1:18769/native/v1/snapshot
curl -X POST -H 'X-Vesper-Client: native' http://127.0.0.1:18769/native/v1/services/lab/media/recheck
```

Replace `recheck` with `silence`, `resume`, `acknowledge/<outage>` or `unacknowledge/<outage>`. Use the snapshot's `outage` ID. Omitting the ID targets the incident open when the server receives the request. HTTP 202 means queued in memory. Check the next snapshots for the result. A queued acknowledgement expires if the incident closes. The server rejects requests with an Origin header or a Host other than its numeric loopback address and port. The client header prevents simple browser form submissions and is not a credential.

Draft probes and notification tests share two dedicated workers. When both are busy, additional tests receive HTTP 503 with `Retry-After: 1`. The daemon continues to accept heartbeats while tests run.

## Watch a real outage and recovery in one process

Run `python3 smoke.py --serve` in a separate terminal. The media endpoint returns HTTP 503 for the first 22 seconds of each minute and HTTP 200 otherwise. Photos, Backups and all TCP checks stay healthy. The fixture also prints subjects received by its local SMTP inbox. In this directory run:

```sh
./native watch demo.yaml demo.db --local --smtp-demo 18766
```

Open **Overview** to see every service, or use the left and right arrows to switch services. Select a check card to change the evidence, latency chart, uptime windows and policy. Pink bars measure the last 40 attempts, including failures. Green means that check passed, red means it failed, and muted bars have no data. The newest sample is on the right. Uptime is the percentage of passing samples in each rolling window, not a duration. Toggle **Incidents** to see the selected check's three latest state changes. Escape quits.

**Check now** runs all enabled checks on the selected service if idle. These results count toward incident thresholds. **Silence 1h** suppresses local mail without stopping checks. **Acknowledge** marks the current incident without closing it. These changes persist in SQLite and queue behind any running check for that service. Wait for the label to change before closing the window.

`--smtp-demo` overrides configured channels and requires `--local`. It connects only to 127.0.0.1 at the specified port using fixed `.invalid` addresses and plaintext SMTP. Use only a local capture server. Normal configured SMTP supports authentication and TLS. Acceptance means the peer accepted the message, not that it reached a person.

## Validate or monitor without a window

```sh
./native validate demo.yaml --local
./native check demo.yaml demo.db --local
./native monitor demo.yaml demo.db --local
```

`validate` reads configuration without opening a database or making a probe. `check` runs once, printing each service and its checks in configuration order. A recorded outage counts as a successful execution. Invalid input or storage errors exit nonzero. `monitor` repeats checks until stopped and prints service updates. It does not start an HTTP server. All modes use the same executable and need its shared libraries.

Use one YAML file or a directory with `_index.yaml` and child files under `machines/`, `services/` and `checks/`. Directory loading needs Linux procfs. It rejects symlinked children, duplicate keys and index/child collisions. Configure `network.allowed_cidrs` for checks. Literal loopback requires both `--local` and `127.0.0.1/32`. `export` writes the assembled configuration without resolving secrets.

HTTP(S) and TCP checks support names and numeric addresses. DNS lookup, connection and redirects share one check timeout. Status-only checks finish at the response headers. `network.max_response_bytes` limits bodies read for `body_contains`. Configure `expected_status`, `headers`, `follow_redirects` and `network.private_ca_file` as needed. Use `{env: NAME}` or `{file: filename}` references for credentials. Keep secrets out of target URLs.

Push checks accept authenticated JSON at `POST /api/heartbeat/machine/service/check`. The daemon returns 200 only after SQLite commits the sample. Retry a 503. A missed deadline changes state without creating a sample. Restarting clears consecutive failure and recovery counts, but keeps confirmed incidents open until fresh evidence resolves them.

Defaults: 30 s interval, 5 s timeout, 90 s stale threshold, three failures to open and two passes to recover. `network.max_concurrent` defaults to 16 services. Due checks within one service run in order. Writes are serialized. The daemon runs configured delivery separately, groups pending incidents by destination, and records retries, rate limits and rejections. On-call providers keep distinct incident keys. The [provider catalog](../docs/notifications.md) describes settings. Recheck dependents on recovery is automatic. Per check the store retains 500 samples, 400 days of hourly rollups and 200 state changes.

## Serve the management dashboard

From the repository root, build the static assets and use a local development instance:

```sh
./wasm/build.sh
VESPER_DEV_MODE=true VESPER_CONFIG_READ_ONLY=true native/native serve
```

`VESPER_CONFIG_DIR`, `VESPER_DATA_DIR`, `VESPER_SECRETS_DIR` and `VESPER_STATIC_DIR` default to `./config`, `./data`, `./secrets` and `wasm/dist`. Use `127.0.0.1:8080` in development. The sole web UI is Blood/Wasm at `/`, using hashes such as `/#/services/lab/media` and `/#/settings`; `/wasm/` is a compatibility entry point for the same dashboard. See [dashboard builds and browser tests](../wasm/README.md). `serve` enables edits unless read-only. The explicit `daemon` command defaults to read-only; set `VESPER_CONFIG_READ_ONLY=false` to enable the desktop and web editors. Changes use a revision check and activate after running jobs finish. Invalid reloads leave the last valid configuration running.

Select **Edit** on a service or **Overview → New service** in the writable desktop client. A new machine/service ID creates both if necessary. New services start paused. **Edit machine** changes site and host service without replacing checks. **Choose icon** searches the daemon's catalog or uploads a local PNG, JPEG or WebP. Uploads persist even if you discard the service draft.

**Edit checks** opens HTTP, TCP and push forms. Switch checks with the arrows. **Timing** controls overrides; leave fields blank to inherit defaults. **Apply** updates the local draft, **Test checks** probes without changing incident history, and **Save service** writes YAML. Dependencies, maintenance, headers and token references use JSON. Keep credentials in the daemon's secret store.

**Reports** loads a snapshot of uptime, hourly latency, state changes and service incidents. Reopen it to refresh. **Channels** shows fleet delivery status. Confirming **Send test** contacts the configured recipient, even if you haven't saved a draft.

Outside development, `serve` requires `VESPER_PUBLIC_URL` (HTTPS origin) and `VESPER_TRUSTED_PROXIES` (comma-separated IPv4 CIDRs). Set `VESPER_LISTEN` to an IPv4 address and port, default `0.0.0.0:8080`. Authenticate users at the proxy. The proxy may rewrite Host; the daemon checks browser origins against the configured public URL. The native client routes are disabled in proxy mode. Only `GET /healthz` is public. Producers must also go through a trusted proxy. CSRF and Origin checks are not login protection.

`native discover --help` describes one-shot and dry-run [Docker label discovery](../docs/discovery.md). `serve` reconciles before starting probes and periodically thereafter when `VESPER_DISCOVER_DOCKER` is configured. This needs writable YAML. Treat Docker access as privileged.
