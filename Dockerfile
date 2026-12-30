# Build with the repository root as context. Blood 0.0.28 targets linux/amd64.
FROM debian:trixie-slim AS toolchain
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git unzip clang clang-19 lld build-essential \
    libwayland-dev libxcb1-dev libxcb-randr0-dev libxkbcommon-dev \
    libfreetype-dev libharfbuzz-dev libfontconfig-dev libjpeg-dev libpng-dev libwebp-dev \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 -o /tmp/blood.tgz https://github.com/anomalyco/blood/releases/download/v0.0.28/blood-0.0.28-linux-x86_64.tar.gz \
    && echo '6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b  /tmp/blood.tgz' | sha256sum -c - \
    && mkdir /opt/blood && tar -C /opt/blood -xzf /tmp/blood.tgz && rm /tmp/blood.tgz
RUN curl -fsSL --retry 3 -o /tmp/wgpu.zip https://github.com/gfx-rs/wgpu-native/releases/download/v29.0.1.1/wgpu-linux-x86_64-release.zip \
    && echo '95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a  /tmp/wgpu.zip' | sha256sum -c - \
    && unzip -q /tmp/wgpu.zip 'include/webgpu/*' lib/libwgpu_native.so -d /usr/local && rm /tmp/wgpu.zip \
    && ldconfig
ENV PATH=/opt/blood:$PATH
WORKDIR /src/native
RUN apt-get update && apt-get install -y --no-install-recommends libssl-dev openssl && rm -rf /var/lib/apt/lists/*
COPY native/package.blood native/package.lock native/icons_image.c native/openssl.c native/resolver.c ./
RUN blood --version && blood pkg fetch

FROM toolchain AS wasm
WORKDIR /src/wasm
COPY wasm/public public/
COPY wasm/*.blood wasm/*.js wasm/build.sh wasm/index.html wasm/styles.css ./
RUN ./build.sh && blood test --release

FROM node:24-trixie-slim AS dashboard-tests
WORKDIR /src/wasm
COPY wasm/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY --from=wasm /src/wasm/dist dist/
COPY wasm/bridge.js wasm/render.test.mjs wasm/benchmark.mjs ./
RUN node --test render.test.mjs && node benchmark.mjs

FROM toolchain AS build
COPY native/*.blood ./
RUN blood check --all-errors && blood build --release -o native

FROM build AS tests
# Blood 0.0.28 cannot update a workspace store inherited from another overlay layer.
RUN --mount=type=cache,target=/root/.cache/blood/v1/ws,sharing=locked blood test --release
COPY --from=dashboard-tests /src/wasm/dist /src/wasm/dist
COPY native/*.py native/legacy-v*.sql native/demo.yaml ./
COPY scripts/test_e2e.py /src/scripts/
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
COPY --from=wasm /src/wasm/dist /app/web
ENV VESPER_CONFIG_DIR=/config VESPER_DATA_DIR=/data VESPER_SECRETS_DIR=/run/secrets \
    VESPER_STATIC_DIR=/app/web VESPER_LISTEN=0.0.0.0:8080
USER 10001:10001
WORKDIR /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["/usr/local/bin/vesper", "healthcheck"]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/vesper"]
CMD ["serve"]
