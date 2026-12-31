FROM node:26-bookworm
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends jq perl git bubblewrap ripgrep procps openssh-client ca-certificates less >/dev/null
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
RUN UV_PYTHON_INSTALL_DIR=/opt/py uv venv -q -p 3.14 /opt/venv && uv pip install -q -p /opt/venv/bin/python pytest==9.2.0
# Codex runs login shells, which reset PATH.
RUN for p in python python3 pytest; do printf '#!/bin/sh\nexec /opt/venv/bin/%s "$@"\n' $p > /usr/local/bin/$p; chmod 755 /usr/local/bin/$p; done
RUN npm i -g --silent @openai/codex@0.180.0 @anthropic-ai/claude-code@2.1.358
