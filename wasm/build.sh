#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out=../web/dist/assets/wasm
mkdir -p "$out"
blood check --all-errors
blood build --release --target wasm32-unknown-unknown --emit cdylib -o "$out/dashboard.wasm"
cp index.html host.js bridge.js editor.js ../web/src/styles.css "$out/"
