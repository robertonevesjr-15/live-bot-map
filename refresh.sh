#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

GIST_ID="${BOT_MAP_GIST_ID:-}"
if [[ -z "$GIST_ID" && -f "$ROOT_DIR/.gist_id" ]]; then
  GIST_ID="$(tr -d '[:space:]' < "$ROOT_DIR/.gist_id")"
fi
if [[ -z "$GIST_ID" ]]; then
  echo "error: BOT_MAP_GIST_ID not set and .gist_id not found" >&2
  exit 1
fi

export BOT_MAP_AGENTS_ROOT="${BOT_MAP_AGENTS_ROOT:-/home/box/agent-data/agents}"
export BOT_MAP_INDEX_DB="${BOT_MAP_INDEX_DB:-/home/box/agent-data/search-index.db}"
export BOT_MAP_CLUSTERS_JSON="${BOT_MAP_CLUSTERS_JSON:-$ROOT_DIR/clusters.json}"
export BOT_MAP_PROJECTS_JSON="${BOT_MAP_PROJECTS_JSON:-$ROOT_DIR/projects.json}"
export BOT_MAP_PUBLISHED_PROJECTS_JSON="${BOT_MAP_PUBLISHED_PROJECTS_JSON:-$ROOT_DIR/published_projects.json}"
export BOT_MAP_TZ="${BOT_MAP_TZ:-Asia/Dubai}"
export BOT_MAP_TZ_ABBR="${BOT_MAP_TZ_ABBR:-GST}"
export OUT="${OUT:-$ROOT_DIR/state/status.json}"

python3 "$ROOT_DIR/scripts/generate.py"

NEW_HASH="$(python3 - "$OUT" <<'PY'
import hashlib, json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
data.pop("generated_at", None)
raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
print(hashlib.sha256(raw).hexdigest())
PY
)"

NOW_EPOCH="$(date +%s)"
STATE_FILE="$ROOT_DIR/state/.last_publish"
FORCE="${BOT_MAP_FORCE_PUBLISH:-0}"

if [[ "$FORCE" != "1" && -f "$STATE_FILE" ]]; then
  PREV_HASH="$(awk 'NR==1{print $1}' "$STATE_FILE" 2>/dev/null || true)"
  PREV_TS="$(awk 'NR==2{print $1}' "$STATE_FILE" 2>/dev/null || echo 0)"
  AGE=$(( NOW_EPOCH - PREV_TS ))
  if [[ "$NEW_HASH" == "$PREV_HASH" && "$AGE" -lt 600 ]]; then
    echo "skip: feed unchanged and published ${AGE}s ago (<600s)"
    exit 0
  fi
fi

gh gist edit "$GIST_ID" -f status.json "$OUT"
printf '%s
%s
' "$NEW_HASH" "$NOW_EPOCH" > "$STATE_FILE"
echo "published: https://gist.githubusercontent.com/robertonevesjr-15/${GIST_ID}/raw/status.json"
