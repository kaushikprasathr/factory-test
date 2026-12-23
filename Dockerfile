# Sandbox for the factory's agents: Claude Code CLI + Python/uv, nothing else.
# Only the product repo is mounted at run time. No GitHub token, no host home directory.
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

# Pinned to the version tested on the host; bump deliberately.
RUN npm install -g @anthropic-ai/claude-code@2.1.353 && npm cache clean --force

USER node
WORKDIR /workspace/repo
# Keep the agent's Python env inside the container, so the host's .venv (macOS) is never touched.
ENV UV_PROJECT_ENVIRONMENT=/home/node/venv \
    UV_CACHE_DIR=/home/node/.cache/uv \
    UV_LINK_MODE=copy \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
