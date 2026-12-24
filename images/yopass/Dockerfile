# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Yopass (end-to-end encrypted secret sharing), rebuilt from the pinned upstream tag.
#
# Changes from upstream's Dockerfile:
#   - license_public.pem is replaced with our own P-256 key, so the license key in
#     apps/misc/yopass/10-secret.sops.yaml (signed with the matching private key)
#     enables the business features (secret requests, OIDC, webhooks, audit log).
#   - runtime base is distroless cc-debian13 (trixie) nonroot instead of cc-debian12.
#   - amd64 only.
# Everything else (Rust server, React frontend, gzip of assets) mirrors upstream.
#
# Outbound TLS (OIDC to Authentik) is rustls 0.23 + aws-lc-rs, which offers the
# hybrid X25519MLKEM768 group first by default.

FROM scratch AS src
# jhaals/yopass tag 17.1.0
ADD https://github.com/jhaals/yopass.git#2949e4718a0c8274f2ceaf62da89726b448aab75 /

FROM rust:1-bookworm@sha256:ee8a3230f0354f37138a93947f3e75893448215e160623e125340aa2da114b1d AS app
RUN apt-get update && apt-get install -y --no-install-recommends cmake clang && rm -rf /var/lib/apt/lists/*
COPY --from=src /rust-toolchain.toml /build/
WORKDIR /build/server
RUN rustup toolchain install
COPY --from=src /server/Cargo.toml /server/Cargo.lock ./
COPY --from=src /server/src ./src
COPY license_public.pem ./src/license_public.pem
ARG VERSION=17.1.0
RUN YOPASS_VERSION="${VERSION}" cargo build --release --locked --bin yopass-server

FROM node:26-bookworm@sha256:46b1474ea201f33d5e7e48161021d9951de265d886ec0e638ebfb430ac3e84be AS website
COPY --from=src /website /website
WORKDIR /website
RUN yarn install --frozen-lockfile --network-timeout 600000 && yarn build
RUN find dist/assets -type f \( -name '*.js' -o -name '*.css' \) -exec gzip -9k {} +

FROM gcr.io/distroless/cc-debian13:nonroot@sha256:147226966a55b5d45e282d5c504872f2b0abcc2ef2a3a7eba44f8e175f872bdd
COPY --from=app /build/server/target/release/yopass-server /yopass-server
COPY --from=website /website/dist /public
USER 65532
ENTRYPOINT ["/yopass-server"]
