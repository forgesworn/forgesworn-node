FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS verified
ARG TARGETARCH
ARG ROOM_BUNDLE_SHA256
COPY --from=room-bundle / /release/
COPY verify-bundle.py /verify-bundle.py
RUN python /verify-bundle.py /release "$ROOM_BUNDLE_SHA256" "$TARGETARCH"

FROM debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2
RUN groupadd --gid 10001 room-node \
    && useradd --uid 10001 --gid room-node --home-dir /data --no-create-home room-node \
    && install -d -o room-node -g room-node -m 0700 /data
COPY --from=verified /release/ /opt/kithmoot-node/
COPY prepare.mjs start.sh /opt/forgesworn-rooms/
USER room-node
WORKDIR /data
ENTRYPOINT ["/bin/sh", "/opt/forgesworn-rooms/start.sh"]
