#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out=dist/assets/wasm
mkdir -p "$out"
blood check --all-errors
blood build --release --target wasm32-unknown-unknown --emit cdylib -o "$out/dashboard.wasm"
cp host.js bridge.js editor.js styles.css "$out/"
cp index.html dist/
cp -R public/. dist/
