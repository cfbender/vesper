# Blood WebAssembly dashboard

The Blood daemon serves React at `/` and this optional prototype at `/wasm/`. Both use the same API, icons and stylesheet. You can open the two dashboards side by side against one database. **Recheck, silence, resume and acknowledge affect the same running monitor in both tabs.**

Build the [native executable](../native/README.md) first. With Blood 0.0.19, `wasm-ld`, Node 24+ and npm installed, run from the repository root:

```sh
npm ci --prefix web
npm run build --prefix web
./wasm/build.sh
node --test wasm/render.test.mjs
mkdir -p .amp/in/orb-backup/dashboard/icons
cp native/demo.yaml .amp/in/orb-backup/dashboard/demo.yaml
VESPER_DATA_DIR=.amp/in/orb-backup/dashboard VESPER_CONFIG_READ_ONLY=false \
  native/native daemon .amp/in/orb-backup/dashboard/demo.yaml .amp/in/orb-backup/dashboard/demo.db 18769 --local
```

Open `/wasm/` on the daemon’s loopback address and port 18769. The demo checks expect the local fixture on port 18765. Without it, the checks report failures. Use a separate database and a configuration without real notification channels for experiments. Rebuild Wasm after each React build because Vite clears `web/dist`. The published image does not include the prototype.

## Test the packaged dashboards

The separate Linux amd64 Blood image includes both dashboards. Its build runs the Blood and Node dashboard tests and `node wasm/benchmark.mjs`. The benchmark uses 100 services with 60 samples each, discards ten warmup iterations and reports 30 measurements per operation. It measures the Wasm call including the JavaScript bridge, excluding network requests, browser layout and paint. CI enforces a 4 MiB linear memory budget for this fixture and reports timings without a runner-dependent time limit.

```sh
docker build -f native/Dockerfile -t vesper:blood .
npm ci --prefix wasm --ignore-scripts
wasm/node_modules/.bin/playwright-core install --with-deps --only-shell chromium
wasm/browser.sh vesper:blood
```

Set `CHROME_BIN` to an existing Chromium executable to skip the browser install. The harness uses Docker's Linux bridge, a temporary loopback port, a paused service, and disposable configuration and data. Chromium runs the same navigation, disconnect/recovery, chart, silence/resume, paused save and provider catalog flows on both routes. It compares heading positions and typography and checks the narrow overview for horizontal overflow. The test proxy forwards requests to the container, preserving the original browser Origin and server security policy.

## What runs in the browser

Blood compiles to a standalone Wasm module. It owns the current route, live snapshot, chart ranges and statistics, settings, notification actions and editor drafts. The JavaScript adapter forwards browser events to Blood and applies the returned HTML, navigation and HTTP requests. It handles fetch, CSRF, browser history, local dates, layout measurements, DOM updates and pointer events. No React runtime or HTMX loads on these routes.

The dashboard keeps the last snapshot visible during an outage and disables monitoring actions until a poll succeeds. Blood tracks snapshot requests separately from each check’s statistics, so a slow response cannot replace newer data. Chart selections survive navigation. Settings fetches provider schemas only when you expand Channel kinds and drops them when you leave the page.

The editor keeps each draft in Wasm memory until you leave the editor. Blood applies edits, validates fields, matches icons, tracks probe results and revisions, and produces the YAML and save requests. JavaScript supplies browser URL parsing and local dates and executes requests, uploads, clipboard writes and downloads. The editor no longer bundles TypeScript or a YAML library. `wasm/build.sh` can run without npm; the npm steps above build React and install the comparison tests’ dependencies.

Polling never replaces an open draft. A revision conflict requires comparing the latest service and choosing to keep or discard edits. Creating a machine and saving its first service are two writes. If the second fails, the machine still exists and you can retry the service.

The native daemon allows Wasm compilation only on `/wasm/`; keep that page’s content security policy intact if you use a reverse proxy. Settings tests send real messages to configured channels. Use local fixtures for testing.
