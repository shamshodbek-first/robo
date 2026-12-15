#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "Installing optional pip packages into $ROOT_DIR/.venv ..."
"$ROOT_DIR/.venv/bin/pip" install -r "$ROOT_DIR/requirements.txt"
echo "Done!"
