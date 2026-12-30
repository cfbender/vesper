# Blood WebAssembly dashboard

This is Vesper's only web dashboard. The Blood daemon serves it at `/`; `/wasm/` remains a compatibility entry point to the same application. Both entry points use the same API, icons, stylesheet and database. **Actions in any tab affect the same running monitor.** React is no longer built or shipped.

> [!WARNING]
> Upgrading an existing Rust deployment requires the [offline migration](../native/MIGRATION.md) before starting the Blood image. Do not rename `vesper.db` or pass it directly to Blood. Keep the old image and database for rollback.

Build the [native executable](../native/README.md) first. With Blood 0.0.28, `wasm-ld`, Node 24+ and npm installed, run from the repository root:

```sh
./wasm/build.sh
npm ci --prefix wasm
node --test wasm/render.test.mjs
mkdir -p .amp/in/orb-backup/dashboard/icons
cp native/demo.yaml .amp/in/orb-backup/dashboard/demo.yaml
VESPER_DATA_DIR=.amp/in/orb-backup/dashboard VESPER_CONFIG_READ_ONLY=false \
  native/native daemon .amp/in/orb-backup/dashboard/demo.yaml .amp/in/orb-backup/dashboard/demo.db 18769 --local
```

Open `/` on the daemon's loopback address and port 18769. The demo checks expect the local fixture on port 18765. Without it, the checks report failures. Use a separate database and a configuration without real notification channels for experiments. `wasm/build.sh` packages the standalone static tree in `wasm/dist`, the daemon's default static directory when run from the repository root. Set `VESPER_STATIC_DIR` to its absolute path if running elsewhere. The published image includes this dashboard.

Navigation uses the existing host's `location.hash` and `hashchange` handling: `/#/`, `/#/machines/<machine>`, `/#/services/<machine>/<service>`, `/#/services/new`, `/#/services/<machine>/<service>/edit`, `/#/incidents`, `/#/incidents/<id>` and `/#/settings`. Filters and editor query parameters go inside the hash, for example `/#/incidents?filter=resolved`. Compatibility URLs use `/wasm/#/…`, not a separate routing scheme.

## Test the packaged dashboard

The root `Dockerfile` builds the Linux amd64 Blood image. Its retained `tests` target includes the Blood and Node dashboard tests and `node wasm/benchmark.mjs`, as well as the native suites; a separate `migration` target builds the offline converter. See [container builds](../native/README.md#build-the-linux-amd64-containers). The benchmark uses 100 services with 60 samples each, discards ten warmup iterations and reports 30 measurements per operation. It measures the Wasm call including the JavaScript bridge, excluding network requests, browser layout and paint. CI enforces a 4 MiB linear memory budget for this fixture and reports timings without a runner-dependent time limit.

```sh
docker build -t vesper:blood .
npm ci --prefix wasm
wasm/node_modules/.bin/playwright-core install --with-deps --only-shell chromium
wasm/browser.sh vesper:blood
```

Set `CHROME_BIN` to an existing Chromium executable to skip the browser install. The harness uses Docker's Linux bridge, a temporary loopback port, a paused service, and disposable configuration and data. Chromium checks navigation, disconnect/recovery, charts, silence/resume, paused saves, provider catalogs and narrow-screen overflow, including the compatibility entry point. The test proxy forwards requests to the container, preserving the original browser Origin and server security policy.

## What runs in the browser

Blood compiles to a standalone Wasm module. It owns the current route, live snapshot, chart ranges and statistics, settings, notification actions and editor drafts. The JavaScript adapter forwards browser events to Blood and applies the returned HTML, navigation and HTTP requests. It handles fetch, CSRF, browser history, local dates, layout measurements, DOM updates and pointer events. No React runtime or HTMX loads on these routes.

The dashboard keeps the last snapshot visible during an outage and disables monitoring actions until a poll succeeds. Blood tracks snapshot requests separately from each check’s statistics, so a slow response cannot replace newer data. Chart selections survive navigation. Settings fetches provider schemas only when you expand Channel kinds and drops them when you leave the page.

The editor keeps each draft in Wasm memory until you leave the editor. Blood applies edits, validates fields, matches icons, tracks probe results and revisions, and produces the YAML and save requests. JavaScript supplies browser URL parsing and local dates and executes requests, uploads, clipboard writes and downloads. The editor does not bundle TypeScript or a YAML library. `wasm/build.sh` runs without npm; `npm ci --prefix wasm` installs test dependencies, not a frontend build toolchain.

Polling never replaces an open draft. A revision conflict requires comparing the latest service and choosing to keep or discard edits. Creating a machine and saving its first service are two writes. If the second fails, the machine still exists and you can retry the service.

The daemon's dashboard Content Security Policy permits same-origin scripts and Wasm compilation. Keep it intact at the reverse proxy for `/` and `/wasm/`. Settings tests send real messages to configured channels. Use local fixtures for testing.
