#!/usr/bin/env bash
# Upload every sample document to a running system: ./scripts/load_samples.sh [base-url]
set -euo pipefail
BASE="${1:-http://localhost:8000}"
cd "$(dirname "$0")/.."
args=()
while IFS= read -r f; do args+=(-F "files=@$f"); done < <(find samples -type f \( -name '*.pdf' -o -name '*.md' \) ! -name sample-questions.md | sort)
curl -sS "${args[@]}" "$BASE/api/documents"
echo
