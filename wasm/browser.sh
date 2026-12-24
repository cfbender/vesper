#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
gateway=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
id=$(docker run -d --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /data:uid=10001,gid=10001 --tmpfs /config:uid=10001,gid=10001 \
  -p 127.0.0.1::8080 -v "$PWD/browser.yaml:/fixture.yaml:ro" \
  -e VESPER_PUBLIC_URL=https://dashboard.test -e VESPER_TRUSTED_PROXIES="$gateway/32" \
  -e VESPER_CONFIG_READ_ONLY=false --entrypoint /bin/sh "${1:-vesper:blood}" \
  -ec 'cp /fixture.yaml /config/_index.yaml; exec vesper serve')
trap 'docker rm -f "$id" >/dev/null' EXIT
url="http://$(docker port "$id" 8080/tcp)"
curl -fs --retry 8 --retry-all-errors --retry-delay 1 "$url/api/snapshot" >/dev/null || { docker logs "$id"; exit 1; }
node browser.mjs "$url"
