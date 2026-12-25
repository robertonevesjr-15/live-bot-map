#!/usr/bin/env python3
"""Strict privacy sanitizer and schema validator for Live Bot Map public status.json."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable, Optional

ALLOWED_STATUS = frozenset({"active", "recent", "idle"})

ALLOWED_DOING = frozenset({
    "Active in chat",
    "Running a routine",
    "Using tools",
    "Browsing the web",
    "Reading files",
    "Writing code",
    "Recently active",
    "Idle",
    "Standing by",
})

ALLOWED_TICKER_WHAT = frozenset({
    "Replied in chat",
    "Received a message",
    "Ran a scheduled routine",
    "Completed a tool call",
    "Checked the web",
    "Updated a file",
    "Ran a command",
    "Checked in",
})

# Forbidden substrings (case-insensitive)
FORBIDDEN_SUBSTRINGS = (
    "http://",
    "https://",
    "ftp://",
    "file://",
    "www.",
    "/home/",
    "/users/",
    "/workspace/",
    "/etc/",
    "/var/",
    "/tmp/",
    "/cursor/",
    "c:\\",
    "mailto:",
)

# Forbidden regex patterns (emails, query strings, token shapes, secret words)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
QUERY_RE = re.compile(r"\?[A-Za-z0-9_.-]+=")
TOKEN_SHAPE_RE = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|Bearer\s+[A-Za-z0-9._~+/=-]{12,}|[A-Fa-f0-9]{32,}|[A-Za-z0-9+/=_-]{28,})"
)
SECRET_WORD_RE = re.compile(
    r"\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|private[_-]?key"
    r"|seed\s+phrase|mnemonic|credit\s+card|ssn|bearer)\b",
    re.IGNORECASE,
)

HEX8_RE = re.compile(r"^[0-9a-f]{8}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")

# Non-visible characters: control chars, bidi overrides, zero-width chars
def has_non_visible_chars(s: str) -> bool:
    for ch in s:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cs", "Co", "Cn"):
            return True
        if cat == "Cf" and ord(ch) not in (0xFE0F, 0x200D):
            # Allow emoji variation selector-16 and ZWJ for emoji names like "📚 Archivist"
            return True
    return False


def contains_forbidden(s: str) -> Optional[str]:
    if not isinstance(s, str):
        return "not a string"
    if has_non_visible_chars(s):
        return "non-visible or control character"
    low = s.lower()
    for sub in FORBIDDEN_SUBSTRINGS:
        if sub in low:
            return f"forbidden substring: {sub}"
    if EMAIL_RE.search(s):
        return "email address detected"
    if QUERY_RE.search(s):
        return "query string detected"
    if TOKEN_SHAPE_RE.search(s):
        return "token-like string detected"
    if SECRET_WORD_RE.search(s):
        return "secret keyword detected"
    return None


def _clean_whitespace(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def sanitize_text(text: Any, max_len: int, fallback: str) -> str:
    if not isinstance(text, str):
        return fallback
    cleaned = _clean_whitespace(text)
    if not cleaned:
        return fallback
    if contains_forbidden(cleaned) is not None:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    if contains_forbidden(cleaned) is not None or not cleaned:
        return fallback
    return cleaned


def sanitize_bot_name(name: Any) -> str:
    return sanitize_text(name, 48, "Unnamed bot")


def sanitize_bot_role(description: Any) -> str:
    if not isinstance(description, str):
        return "General-purpose assistant"
    raw = description.strip()
    if not raw:
        return "General-purpose assistant"
    # Extract first sentence (up to newline or sentence-ending punctuation)
    first_line = raw.splitlines()[0].strip()
    if first_line.endswith(":") and len(first_line) <= 32:
        return "General-purpose assistant"
    m = re.match(r"^(.+?[.!?])(?:\s|$)", first_line)
    sentence = m.group(1) if m else first_line
    return sanitize_text(sentence, 110, "General-purpose assistant")


def sanitize_cluster_name(name: Any) -> str:
    return sanitize_text(name, 60, "Other")


def sanitize_project_name(name: Any) -> str:
    return sanitize_text(name, 40, "Project")


def _check_keys(obj: Any, expected: set[str], label: str) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    actual = set(obj.keys())
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise ValueError(f"{label} key mismatch: missing={missing} extra={extra}")


def _check_str(val: Any, label: str, max_len: int, allow_empty: bool = False) -> None:
    if not isinstance(val, str):
        raise ValueError(f"{label} must be a string")
    if not allow_empty and not val.strip():
        raise ValueError(f"{label} must be non-empty")
    if len(val) > max_len:
        raise ValueError(f"{label} exceeds max length {max_len}")
    reason = contains_forbidden(val)
    if reason is not None:
        raise ValueError(f"{label} failed privacy check: {reason}")


def _check_int(val: Any, label: str, min_val: int = 0) -> None:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{label} must be an integer")
    if val < min_val:
        raise ValueError(f"{label} must be >= {min_val}")


def validate_feed_schema(
    feed: Any,
    approved_project_slugs: Optional[Iterable[str]] = None,
) -> None:
    """Validate public status.json strictly. Raises ValueError on any violation."""
    _check_keys(
        feed,
        {"generated_at", "tz", "tz_abbr", "stats", "clusters", "bots", "projects", "ticker"},
        "feed",
    )
    _check_str(feed["generated_at"], "generated_at", 40)
    if not ISO_RE.match(feed["generated_at"]):
        raise ValueError("generated_at must be ISO-8601")
    _check_str(feed["tz"], "tz", 64)
    _check_str(feed["tz_abbr"], "tz_abbr", 16)

    stats = feed["stats"]
    _check_keys(
        stats,
        {"total_bots", "active_now", "active_today", "idle", "total_routines", "events_24h"},
        "stats",
    )
    for k in stats:
        _check_int(stats[k], f"stats.{k}", 0)

    clusters = feed["clusters"]
    if not isinstance(clusters, list) or len(clusters) == 0:
        raise ValueError("clusters must be a non-empty list")
    cluster_ids: set[str] = set()
    for i, c in enumerate(clusters):
        _check_keys(c, {"id", "name", "color"}, f"clusters[{i}]")
        _check_str(c["id"], f"clusters[{i}].id", 32)
        if not SLUG_RE.match(c["id"]):
            raise ValueError(f"clusters[{i}].id invalid slug")
        _check_str(c["name"], f"clusters[{i}].name", 60)
        _check_str(c["color"], f"clusters[{i}].color", 7)
        if not COLOR_RE.match(c["color"]):
            raise ValueError(f"clusters[{i}].color invalid hex color")
        if c["id"] in cluster_ids:
            raise ValueError(f"duplicate cluster id: {c['id']}")
        cluster_ids.add(c["id"])

    bots = feed["bots"]
    if not isinstance(bots, list) or len(bots) == 0:
        raise ValueError("bots must be a non-empty list")
    bot_ids: set[str] = set()
    approved_set = set(approved_project_slugs) if approved_project_slugs is not None else None

    for i, b in enumerate(bots):
        _check_keys(
            b,
            {
                "id",
                "name",
                "role",
                "cluster",
                "status",
                "last_active",
                "doing",
                "activity_score",
                "events_24h",
                "routines",
                "projects",
            },
            f"bots[{i}]",
        )
        _check_str(b["id"], f"bots[{i}].id", 8)
        if not HEX8_RE.match(b["id"]):
            raise ValueError(f"bots[{i}].id must be 8 lowercase hex chars")
        if b["id"] in bot_ids:
            raise ValueError(f"duplicate bot id: {b['id']}")
        bot_ids.add(b["id"])

        _check_str(b["name"], f"bots[{i}].name", 48)
        _check_str(b["role"], f"bots[{i}].role", 110)
        if b["cluster"] not in cluster_ids:
            raise ValueError(f"bots[{i}].cluster unknown: {b['cluster']}")
        if b["status"] not in ALLOWED_STATUS:
            raise ValueError(f"bots[{i}].status invalid: {b['status']}")
        if b["last_active"] is not None:
            _check_str(b["last_active"], f"bots[{i}].last_active", 40)
            if not ISO_RE.match(b["last_active"]):
                raise ValueError(f"bots[{i}].last_active must be ISO-8601")
        if b["doing"] not in ALLOWED_DOING:
            raise ValueError(f"bots[{i}].doing not allowlisted: {b['doing']}")
        _check_int(b["activity_score"], f"bots[{i}].activity_score", 0)
        if b["activity_score"] > 100:
            raise ValueError(f"bots[{i}].activity_score must be <= 100")
        _check_int(b["events_24h"], f"bots[{i}].events_24h", 0)
        _check_int(b["routines"], f"bots[{i}].routines", 0)
        if not isinstance(b["projects"], list):
            raise ValueError(f"bots[{i}].projects must be a list")
        for ps in b["projects"]:
            _check_str(ps, f"bots[{i}].projects[]", 40)
            if not SLUG_RE.match(ps):
                raise ValueError(f"bots[{i}].projects slug invalid: {ps}")
            if approved_set is not None and ps not in approved_set:
                raise ValueError(f"bots[{i}].projects unapproved slug: {ps}")

    if stats["total_bots"] != len(bots):
        raise ValueError("stats.total_bots does not match len(bots)")

    projects = feed["projects"]
    if not isinstance(projects, list):
        raise ValueError("projects must be a list")
    seen_proj: set[str] = set()
    for i, p in enumerate(projects):
        _check_keys(p, {"slug", "name", "bots"}, f"projects[{i}]")
        _check_str(p["slug"], f"projects[{i}].slug", 40)
        if not SLUG_RE.match(p["slug"]):
            raise ValueError(f"projects[{i}].slug invalid")
        if approved_set is not None and p["slug"] not in approved_set:
            raise ValueError(f"projects[{i}].slug not approved: {p['slug']}")
        if p["slug"] in seen_proj:
            raise ValueError(f"duplicate project slug: {p['slug']}")
        seen_proj.add(p["slug"])
        _check_str(p["name"], f"projects[{i}].name", 40)
        if not isinstance(p["bots"], list):
            raise ValueError(f"projects[{i}].bots must be a list")
        for bid in p["bots"]:
            if bid not in bot_ids:
                raise ValueError(f"projects[{i}].bots references unknown bot: {bid}")

    ticker = feed["ticker"]