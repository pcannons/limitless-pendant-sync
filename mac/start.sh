#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [[ -f .env ]]; then
    set -a
    source .env
    set +a
fi
if [[ ! -x .venv/bin/pendant || ! -s models/ggml-base.en.bin ]]; then
    echo "Finish the setup first: run ./mac/setup.sh in Terminal." >&2
    exit 1
fi
if [[ -z "${PENDANT_ALLOWED_LOGINS:-}" ]]; then
    if ! command -v tailscale >/dev/null; then
        echo "Turn on Tailscale’s command-line tool on this Mac, so Pendant can see who is signed in." >&2
        exit 1
    fi
    if ! PENDANT_ALLOWED_LOGINS=$(tailscale status --json | .venv/bin/python -c '
import json, sys
status = json.load(sys.stdin)
if status.get("BackendState") != "Running":
    sys.exit(1)
print(status["User"][str(status["Self"]["UserID"])]["LoginName"])
'); then
        echo "Open Tailscale on this Mac and sign in." >&2
        exit 1
    fi
    export PENDANT_ALLOWED_LOGINS
fi
exec .venv/bin/python server.py
