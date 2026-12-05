# Build-time dependencies, never apk add inside the running backup/mirror job.
FROM alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc
RUN apk add --no-cache rsync wget ca-certificates \
    && rsync --version && wget --version
