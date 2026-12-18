#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
PYTHON="$PWD/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
    echo "[ERROR] Virtual environment not found." >&2
    exit 1
fi
echo "Stop ARM before continuing. All working data and pending operations will be cleared."
read -r -p "Type CLEAR-ALL to continue: " confirm
[[ "$confirm" == "CLEAR-ALL" ]] || exit 1
exec "$PYTHON" -u arm_clear_journal.py --full --apply --confirm CLEAR-ALL --discard-pending
