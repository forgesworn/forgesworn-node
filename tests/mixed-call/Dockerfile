FROM debian:trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium nodejs iproute2 iptables libnss3-tools ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
