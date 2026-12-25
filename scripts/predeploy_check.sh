#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

OUT_FILE="$TMP_DIR/status.json"

BOT_MAP_AGENTS_ROOT="$ROOT_DIR/tests/fixtures/agents" \
BOT_MAP_CLUSTERS_JSON="$ROOT_DIR/tests/fixtures/clusters.json" \
BOT_MAP_PROJECTS_JSON="$ROOT_DIR/tests/fixtures/projects.json" \
BOT_MAP_PUBLISHED_PROJECTS_JSON="$ROOT_DIR/tests/fixtures/published_projects.json" \
BOT_MAP_INDEX_DB="" \
BOT_MAP_TZ="Asia/Dubai" \
BOT_MAP_TZ_ABBR="GST" \
OUT="$OUT_FILE" \
python3 "$ROOT_DIR/scripts/generate.py"

python3 - "$ROOT_DIR" "$OUT_FILE" <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
out_file = Path(sys.argv[2])
sys.path.insert(0, str(root / "scripts"))
import feed_schema

feed = json.loads(out_file.read_text(encoding="utf-8"))
approved = set(json.loads((root / "tests/fixtures/published_projects.json").read_text(encoding="utf-8")))
catalog = json.loads((root / "tests/fixtures/projects.json").read_text(encoding="utf-8"))
catalog_slugs = {p["slug"] for p in catalog.get("projects", [])}

# 1. Strict schema validation
feed_schema.validate_feed_schema(feed, approved_project_slugs=approved)

# 2. Approved project slugs present in fixture catalog must match emitted slugs exactly
expected_slugs = approved & catalog_slugs
emitted_slugs = {p["slug"] for p in feed["projects"]}
if emitted_slugs != expected_slugs:
    raise SystemExit(f"Project slug mismatch: expected={expected_slugs}, emitted={emitted_slugs}")

# 3. Verify sanitizer caught secret/URL in fixture bot bbbbbbbb
bot_b = next(b for b in feed["bots"] if b["id"] == "bbbbbbbb")
if bot_b["role"] != "General-purpose assistant":
    raise SystemExit(f"Sanitizer failed to redact unsafe role: {bot_b['role']!r}")

# 4. Negative schema tests: ensure forbidden content is rejected
bad_feed = json.loads(json.dumps(feed))
bad_feed["bots"][0]["role"] = "Visits https://secret.internal/admin"
try:
    feed_schema.validate_feed_schema(bad_feed, approved_project_slugs=approved)
    raise SystemExit("Validator failed to reject URL in role")
except ValueError:
    pass

bad_feed2 = json.loads(json.dumps(feed))
bad_feed2["bots"][0]["doing"] = "Running rm -rf /tmp"
try:
    feed_schema.validate_feed_schema(bad_feed2, approved_project_slugs=approved)
    raise SystemExit("Validator failed to reject non-allowlisted doing string")
except ValueError:
    pass

print(f"predeploy_check: PASS ({len(feed['bots'])} fixture bots, projects={sorted(emitted_slugs)})")
PY
