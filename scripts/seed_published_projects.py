#!/usr/bin/env python3
"""Manage approved project slugs in published_projects.json."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or update published_projects.json allowlist.")
    parser.add_argument("--projects", default="projects.json", help="Path to projects.json")
    parser.add_argument("--published", default="published_projects.json", help="Path to published_projects.json")
    parser.add_argument("--approve", action="append", default=[], help="Slug to approve")
    parser.add_argument("--revoke", action="append", default=[], help="Slug to revoke")
    parser.add_argument("--dry-run", action="store_true", help="Show changes without writing")
    args = parser.parse_args()

    proj_path = Path(args.projects)
    pub_path = Path(args.published)

    catalog = json.loads(proj_path.read_text(encoding="utf-8")) if proj_path.exists() else {"projects": []}
    catalog_slugs = {
        str(p.get("slug")).strip().lower()
        for p in catalog.get("projects", [])
        if isinstance(p, dict) and p.get("slug")
    }

    current = set(json.loads(pub_path.read_text(encoding="utf-8"))) if pub_path.exists() else set()
    updated = set(current)

    for s in args.approve:
        slug = s.strip().lower()
        if slug not in catalog_slugs:
            raise SystemExit(f"error: slug {slug!r} not found in {proj_path}")
        updated.add(slug)

    for s in args.revoke:
        updated.discard(s.strip().lower())

    result = sorted(updated)
    if args.dry_run or (not args.approve and not args.revoke):
        print(json.dumps(result, indent=2))
        return 0

    pub_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"updated {pub_path}: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
