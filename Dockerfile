# Sandbox for the factory's agents: Claude Code CLI + Python/uv, nothing else.
# Only the product repo is mounted at run time. No GitHub token, no host home directory.

# Opengrep, for the product repo's security check. The version and SHA-256 must match OPENGREP_VERSION and
# OPENGREP_FILES in the product's scripts/security_check.py; if they don't, the check downloads its own (170 MB per run).
FROM node:22-bookworm-slim AS opengrep
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      arm64) file=opengrep_linux_aarch64 sha=135a399a546e555f386dec49fd66ccd4a569245d0e304b0109974c98d97470ca ;; \
      amd64) file=opengrep_linux_x86 sha=c5c4eaa125fb86348107e90faedee4fb8dfcd69b02eede3d035a7dd798e73a74 ;; \
      *) echo "No Opengrep for $TARGETARCH" >&2; exit 1 ;; \
    esac \
 && curl -fsSL --retry 3 -o /opengrep "https://github.com/opengrep/opengrep/releases/download/v2.2.0/$file" \
 && echo "$sha  /opengrep" | sha256sum -c -

FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

# Pinned to the version tested on the host; bump deliberately.
RUN npm install -g @anthropic-ai/claude-code@2.1.353 && npm cache clean --force

COPY --from=opengrep --chown=node:node --chmod=755 /opengrep /home/node/.cache/opengrep/2.2.0/opengrep
RUN chown node:node /home/node/.cache /home/node/.cache/opengrep /home/node/.cache/opengrep/2.2.0

USER node
WORKDIR /workspace/repo
# Keep the agent's Python env inside the container, so the host's .venv (macOS) is never touched.
ENV UV_PROJECT_ENVIRONMENT=/home/node/venv \
    UV_CACHE_DIR=/home/node/.cache/uv \
    UV_LINK_MODE=copy \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
