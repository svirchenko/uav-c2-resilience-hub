# Multi-stage build for the C++20 UAV Edge Companion Agent (`edge-agent`).
# Build from repository root so both proto/ and edge-agent/ are in context:
#   docker build -f edge-agent/Dockerfile -t uav-edge-agent:latest .

FROM debian:bookworm-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential \
      ca-certificates \
      cmake \
      curl \
      libgrpc++-dev \
      libprotobuf-dev \
      libsqlite3-dev \
      pkg-config \
      protobuf-compiler-grpc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY proto ./proto
COPY edge-agent ./edge-agent

RUN cmake -S /src/edge-agent -B /src/edge-agent/build/release \
      -DCMAKE_BUILD_TYPE=Release \
      -DEDGE_ENABLE_SANITIZERS=OFF \
      -DEDGE_BUILD_TESTS=OFF \
      -DEDGE_BUILD_GRPC=ON \
    && cmake --build /src/edge-agent/build/release --target edge-agent -j"$(nproc)" \
    && strip /src/edge-agent/build/release/edge-agent

FROM debian:bookworm-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      iproute2 \
      iptables \
      libgrpc++1.51 \
      libprotobuf32 \
      libsqlite3-0 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system edgeagent \
    && useradd --system --gid edgeagent --home /var/lib/edge-agent edgeagent \
    && mkdir -p /var/lib/edge-agent \
    && chown -R edgeagent:edgeagent /var/lib/edge-agent

COPY --from=builder /src/edge-agent/build/release/edge-agent /usr/local/bin/edge-agent

USER edgeagent

EXPOSE 9101

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -fsS http://localhost:9101/healthz || exit 1

ENTRYPOINT ["/usr/local/bin/edge-agent"]
