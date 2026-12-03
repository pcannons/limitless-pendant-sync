#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [[ ! -x .venv/bin/pendant || ! -s models/ggml-base.en.bin ]]; then
    echo "Run ./mac/setup.sh first." >&2
    exit 1
fi
if [[ -z "${PENDANT_ALLOWED_LOGINS:-}" ]]; then
    if ! PENDANT_ALLOWED_LOGINS=$(tailscale status --json | .venv/bin/python -c '
import json, sys
status = json.load(sys.stdin)
if status.get("BackendState") != "Running":
    sys.exit(1)
print(status["User"][str(status["Self"]["UserID"])]["LoginName"])
'); then
        echo "Sign in to Tailscale on the Mac, or set PENDANT_ALLOWED_LOGINS to the iPhone user’s Tailscale login." >&2
        exit 1
    fi
    export PENDANT_ALLOWED_LOGINS
fi
exec .venv/bin/python server.py
