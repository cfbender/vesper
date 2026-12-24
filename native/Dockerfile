# Build with the repository root as context. Blood 0.0.19 targets linux/amd64.
FROM node:24-trixie-slim AS web
WORKDIR /src/web
COPY web/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build && test -s dist/index.html

FROM debian:trixie-slim AS toolchain
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git unzip clang clang-19 lld build-essential \
    libwayland-dev libxcb1-dev libxcb-randr0-dev libxkbcommon-dev \
    libfreetype-dev libharfbuzz-dev libfontconfig-dev libjpeg-dev libpng-dev libwebp-dev \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 -o /tmp/blood.tgz https://github.com/anomalyco/blood/releases/download/v0.0.19/blood-0.0.19-linux-x86_64.tar.gz \
    && echo '1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8  /tmp/blood.tgz' | sha256sum -c - \
    && mkdir /opt/blood && tar -C /opt/blood -xzf /tmp/blood.tgz && rm /tmp/blood.tgz
RUN curl -fsSL --retry 3 -o /tmp/wgpu.zip https://github.com/gfx-rs/wgpu-native/releases/download/v29.0.1.1/wgpu-linux-x86_64-release.zip \
    && echo '95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a  /tmp/wgpu.zip' | sha256sum -c - \
    && unzip -q /tmp/wgpu.zip 'include/webgpu/*' lib/libwgpu_native.so -d /usr/local && rm /tmp/wgpu.zip \
    && mkdir /usr/local/include/blood-uapi && cp -rL /usr/include/x86_64-linux-gnu/asm /usr/local/include/blood-uapi/ && ldconfig
ENV PATH=/opt/blood:$PATH BLOOD_CC=/src/native/linux-cc
WORKDIR /src/native
RUN apt-get update && apt-get install -y --no-install-recommends libssl-dev openssl && rm -rf /var/lib/apt/lists/*
COPY native/package.blood native/package.lock native/linux-cc native/icons_image.c native/openssl.c native/resolver.c ./
RUN blood --version && blood pkg fetch

FROM toolchain AS wasm
WORKDIR /src/wasm
COPY web/src/styles.css /src/web/src/
COPY wasm/*.blood wasm/*.js wasm/build.sh wasm/index.html ./
RUN ./build.sh && blood test --release

FROM web AS dashboards
COPY --from=wasm /src/web/dist/assets/wasm dist/assets/wasm
COPY wasm/bridge.js wasm/render.test.mjs wasm/benchmark.mjs /src/wasm/
RUN node --test ../wasm/render.test.mjs && node ../wasm/benchmark.mjs

FROM toolchain AS build
COPY native/*.blood ./
RUN blood check --all-errors && blood build --release -o native

FROM build AS tests
RUN blood test --release
COPY --from=dashboards /src/web/dist /src/web/dist
COPY native/*.py native/demo.yaml ./
COPY scripts/test_e2e.py /src/scripts/
COPY crates/engine/src/store.rs /src/crates/engine/src/
COPY examples/config /src/examples/config
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
CMD ["sh", "-ec", "./native validate ../examples/config && python3 tls_smoke.py && python3 smoke.py && python3 api_smoke.py && python3 discover_smoke.py ./native && python3 ../scripts/test_e2e.py ./native && cd .. && python3 native/migration_smoke.py"]

FROM debian:trixie-slim AS migration
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
COPY native/migrate.py /opt/vesper/migrate.py
USER 10001:10001
ENTRYPOINT ["python3", "-B", "/opt/vesper/migrate.py"]

FROM debian:trixie-slim AS runtime
COPY --from=toolchain /usr/local/lib/libwgpu_native.so /usr/local/lib/
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tini libssl3t64 \
    libwayland-client0 libxcb1 libxcb-randr0 libxkbcommon0 libfreetype6 libharfbuzz0b \
    libfontconfig1 libjpeg62-turbo libpng16-16t64 libwebp7 \
    && rm -rf /var/lib/apt/lists/* && ldconfig \
    && install -d -o 10001 -g 10001 -m 0750 /data /config \
    && install -d -o root -g 10001 -m 0750 /run/secrets
COPY --from=build /src/native/native /usr/local/bin/vesper
COPY --from=dashboards /src/web/dist /app/web
ENV VESPER_CONFIG_DIR=/config VESPER_DATA_DIR=/data VESPER_SECRETS_DIR=/run/secrets \
    VESPER_STATIC_DIR=/app/web VESPER_LISTEN=0.0.0.0:8080
USER 10001:10001
WORKDIR /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["/usr/local/bin/vesper", "healthcheck"]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/vesper"]
CMD ["serve"]
