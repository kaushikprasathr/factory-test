# Sandbox for the factory's agents, and for the host's own tests and checks: Claude Code CLI, Python/uv, Opengrep,
# PostgreSQL and a browser. Only the product repo is mounted at run time. No GitHub token, no host home directory.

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

# Betterleaks, which finds leaked secrets. The successor of Gitleaks, by the same author.
FROM node:22-bookworm-slim AS betterleaks
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      arm64) arch=arm64 sha=8790663ed57553f56aa8b750773c745fc900a5bf88055a224317fea37f096927 ;; \
      amd64) arch=x64 sha=08300905d9c526a19712779ba05084a734ed9fdcc633da72a8ec4a708a6ba2ac ;; \
      *) echo "No Betterleaks for $TARGETARCH" >&2; exit 1 ;; \
    esac \
 && curl -fsSL --retry 3 -o /b.tgz "https://github.com/betterleaks/betterleaks/releases/download/v2.0.3/betterleaks_2.0.3_linux_$arch.tar.gz" \
 && echo "$sha  /b.tgz" | sha256sum -c - && tar xzf /b.tgz -C / betterleaks

FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# PostgreSQL 16 from its official package source. The key's SHA-256 is checked, so a swapped key stops the build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && curl -fsSL --retry 3 -o /usr/share/keyrings/pgdg.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && echo "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76  /usr/share/keyrings/pgdg.asc" | sha256sum -c - \
 && echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16 \
 && apt-get purge -y curl && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*
ENV PATH=/usr/lib/postgresql/16/bin:$PATH PGDATA=/home/node/pgdata

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

# The browser for Playwright tests (Chromium without a window). The version must match @playwright/test in the product's
# package.json: each version of Playwright works only with its own browser.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
# Two steps, so a failed download of the browser (130 MB) doesn't repeat the first one.
RUN npx --yes playwright@1.66.1 install-deps chromium && rm -rf /var/lib/apt/lists/* /root/.npm
RUN npx --yes playwright@1.66.1 install --only-shell chromium && rm -rf /root/.npm

# Pinned to the version tested on the host; bump deliberately.
RUN npm install -g @anthropic-ai/claude-code@2.1.353 && npm cache clean --force

COPY --from=opengrep --chown=node:node --chmod=755 /opengrep /home/node/.cache/opengrep/2.2.0/opengrep
RUN chown node:node /home/node/.cache /home/node/.cache/opengrep /home/node/.cache/opengrep/2.2.0

COPY --from=betterleaks --chmod=755 /betterleaks /usr/local/bin/
COPY --chmod=644 docker/betterleaks.toml /etc/betterleaks.toml
COPY --chmod=755 docker/factory-entry docker/reset-db docker/secret-check /usr/local/bin/

USER node
# npm packages may not run their own install scripts: that is how most harmful packages do their damage.
ENV npm_config_ignore_scripts=true npm_config_audit=false npm_config_fund=false npm_config_update_notifier=false
RUN mkdir -p /home/node/.npm
# The test database. It is reachable only from inside the container. The product connects as "app", an ordinary
# user: an administrator would skip row-level security, so tests of tenant isolation would prove nothing.
RUN initdb -U factory_admin --auth-local=trust --auth-host=scram-sha-256 --encoding=UTF8 --locale=C.UTF-8 >/dev/null \
 && printf "listen_addresses = '127.0.0.1'\nunix_socket_directories = '/tmp'\nfsync = off\n" >> "$PGDATA/postgresql.conf" \
 && pg_ctl -w start >/dev/null \
 && psql -h /tmp -U factory_admin -d postgres -qc "CREATE ROLE app LOGIN PASSWORD 'app' NOSUPERUSER NOBYPASSRLS" \
 && pg_ctl -w stop >/dev/null
RUN uv python install 3.12
WORKDIR /workspace/repo
# Keep the agent's Python env inside the container, so the host's .venv (macOS) is never touched.
ENV UV_PROJECT_ENVIRONMENT=/home/node/venv \
    UV_CACHE_DIR=/home/node/.cache/uv \
    UV_LINK_MODE=copy \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

ENTRYPOINT ["factory-entry"]
