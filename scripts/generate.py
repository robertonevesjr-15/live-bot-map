#!/usr/bin/env python3
"""Read-only, privacy-gated generator for Live Bot Map public status.json."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from feed_schema import (
    ALLOWED_DOING,
    ALLOWED_TICKER_WHAT,
    sanitize_bot_name,
    sanitize_bot_role,
    sanitize_cluster_name,
    sanitize_project_name,
    validate_feed_schema,
)

HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_noatime_fallbacks = 0


def open_readonly_fd(path: Path) -> int:
    """Open a regular file read-only with O_NOATIME when permitted, falling back on EPERM."""
    global _noatime_fallbacks
    flags = os.O_RDONLY | getattr(os, "O_NOATIME", 0)
    try:
        fd = os.open(str(path), flags)
    except PermissionError:
        _noatime_fallbacks += 1
        fd = os.open(str(path), os.O_RDONLY)
    except OSError as exc:
        if exc.errno == errno.EPERM:
            _noatime_fallbacks += 1
            fd = os.open(str(path), os.O_RDONLY)
        else:
            raise
    return fd


def read_regular_bytes(path: Path, tail_bytes: Optional[int] = None) -> bytes:
    st = os.lstat(str(path))
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    fd = open_readonly_fd(path)
    try:
        if tail_bytes is not None and st.st_size > tail_bytes:
            os.lseek(fd, st.st_size - tail_bytes, os.SEEK_SET)
        chunks = []
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            chunks.append(buf)
        return b"".join(chunks)
    finally:
        os.close(fd)


def copy_regular_file_stable(src: Path, dst: Path, retries: int = 3) -> bool:
    """Byte-copy a regular file verifying stat stability (size, mtime_ns, ino)."""
    for _ in range(retries):
        st1 = os.lstat(str(src))
        if not stat.S_ISREG(st1.st_mode):
            return False
        fd = open_readonly_fd(src)
        try:
            with open(dst, "wb") as out:
                while True:
                    buf = os.read(fd, 131072)
                    if not buf:
                        break
                    out.write(buf)
        finally:
            os.close(fd)
        st2 = os.lstat(str(src))
        if (st1.st_size, st1.st_mtime_ns, st1.st_ino) == (
            st2.st_size,
            st2.st_mtime_ns,
            st2.st_ino,
        ):
            return True
    return False


def canonical_agent_id(folder_name: str) -> Optional[str]:
    if HEX32_RE.match(folder_name):
        return folder_name.lower()
    if UUID_RE.match(folder_name):
        return folder_name.replace("-", "").lower()
    return None


def parse_timestamp_sec(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        # Heuristic: > 1e11 is milliseconds
        return float(val) / 1000.0 if val > 1e11 else float(val)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s).timestamp()
        except ValueError:
            return None
    return None


def map_audit_event_to_labels(obj: dict[str, Any]) -> tuple[str, str]:
    """Map an audit.jsonl event strictly to allowlisted generic doing/ticker strings."""
    kind = str(
        obj.get("tool")
        or obj.get("tool_name")
        or obj.get("action")
        or obj.get("event")
        or obj.get("type")
        or ""
    ).lower()
    if any(k in kind for k in ("web", "search", "fetch", "http", "browser")):
        return ("Browsing the web", "Checked the web")
    if any(k in kind for k in ("read", "glob", "grep", "file", "write", "edit")):
        return ("Reading files", "Updated a file")
    if any(k in kind for k in ("shell", "exec", "bash", "code", "git")):
        return ("Writing code", "Ran a command")
    if any(k in kind for k in ("routine", "automation", "cron", "schedule")):
        return ("Running a routine", "Ran a scheduled routine")
    if any(k in kind for k in ("chat", "message", "reply", "send")):
        return ("Active in chat", "Replied in chat")
    return ("Using tools", "Completed a tool call")


def scan_single_agent(agent_dir: Path, canonical_id: str, audit_tail_bytes: int, now_ts: float) -> Optional[dict[str, Any]]:
    profile_path = agent_dir / "profile.json"
    try:
        raw_profile = read_regular_bytes(profile_path)
        profile = json.loads(raw_profile.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(profile, dict):
        return None

    pub_id = canonical_id[:8]
    raw_name = profile.get("name") or profile.get("title") or ""
    raw_desc = profile.get("description") or ""
    name = sanitize_bot_name(raw_name)
    role = sanitize_bot_role(raw_desc)

    latest_ts: Optional[float] = None
    latest_doing: Optional[str] = None
    events_24h = 0
    ticker_events: list[tuple[float, str]] = []

    # Optional audit.jsonl tail
    audit_path = agent_dir / "audit.jsonl"
    if audit_path.exists():
        try:
            raw_tail = read_regular_bytes(audit_path, tail_bytes=audit_tail_bytes)
            lines = raw_tail.decode("utf-8", "replace").splitlines()
            # Drop potentially truncated first line if file exceeded tail_bytes
            if len(raw_tail) >= audit_tail_bytes and lines:
                lines = lines[1:]
            cutoff_24h = now_ts - 86400.0
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = None
                for k in ("timestamp_ms", "timestamp", "ts", "at", "created_at", "time"):
                    if k in obj:
                        ts = parse_timestamp_sec(obj[k])
                        if ts is not None:
                            break
                if ts is None:
                    continue
                doing_lbl, ticker_lbl = map_audit_event_to_labels(obj)
                if ts >= cutoff_24h:
                    events_24h += 1
                if latest_ts is None or ts > latest_ts:
                    latest_ts = ts
                    latest_doing = doing_lbl
                ticker_events.append((ts, ticker_lbl))
        except Exception:
            pass

    # Optional automations/*/automation.json and runs.json
    routines = 0
    auto_dir = agent_dir / "automations"
    if auto_dir.is_dir():
        try:
            for entry in os.listdir(str(auto_dir)):
                sub = auto_dir / entry
                if not sub.is_dir():
                    continue
                aj = sub / "automation.json"
                if aj.exists():
                    try:
                        adata = json.loads(read_regular_bytes(aj).decode("utf-8"))
                        if isinstance(adata, dict) and adata.get("enabled", True) is not False:
                            routines += 1
                    except Exception:
                        pass
                rj = sub / "runs.json"
                if rj.exists():
                    try:
                        rdata = json.loads(read_regular_bytes(rj).decode("utf-8"))
                        runs = rdata if isinstance(rdata, list) else (rdata.get("runs", []) if isinstance(rdata, dict) else [])
                        cutoff_24h = now_ts - 86400.0
                        for run in runs[-20:]:
                            if not isinstance(run, dict):
                                continue
                            ts = None
                            for k in ("finished_at", "started_at", "timestamp_ms", "timestamp", "at"):
                                if k in run:
                                    ts = parse_timestamp_sec(run[k])
                                    if ts is not None:
                                        break
                            if ts is not None:
                                if ts >= cutoff_24h:
                                    events_24h += 1
                                if latest_ts is None or ts > latest_ts:
                                    latest_ts = ts
                                    latest_doing = "Running a routine"
                                ticker_events.append((ts, "Ran a scheduled routine"))
                    except Exception:
                        pass
        except Exception:
            pass

    return {
        "canonical_id": canonical_id,
        "id": pub_id,
        "name": name,
        "role": role,
        "latest_ts": latest_ts,
        "latest_doing": latest_doing,
        "events_24h": events_24h,
        "routines": routines,
        "ticker_events": ticker_events[-15:],
    }


def load_chat_overlay(db_path: Path, now_ts: float) -> tuple[bool, dict[str, dict[str, Any]], list[tuple[float, str, str]]]:
    """Copy search-index.db (+ wal/journal) to temp dir and read ONLY agent_id, timestamp_ms, role."""
    if not db_path.exists():
        return (False, {}, [])
    with tempfile.TemporaryDirectory(prefix="botmap-idx-") as td:
        tmp_db = Path(td) / "search-index.db"
        try:
            if not copy_regular_file_stable(db_path, tmp_db):
                return (False, {}, [])
            for ext in ("-wal", "-journal"):
                side = Path(str(db_path) + ext)
                if side.exists():
                    if not copy_regular_file_stable(side, Path(str(tmp_db) + ext)):
                        return (False, {}, [])
        except Exception:
            return (False, {}, [])

        per_agent: dict[str, dict[str, Any]] = {}
        recent_events: list[tuple[float, str, str]] = []
        cutoff_24h_ms = int((now_ts - 86400.0) * 1000)

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
            cur = conn.cursor()
            # Strictly read ONLY agent_id, timestamp_ms, role — NEVER body/text!
            cur.execute(
                "SELECT agent_id, MAX(timestamp_ms), COUNT(*), "
                "SUM(CASE WHEN timestamp_ms >= ? THEN 1 ELSE 0 END) "
                "FROM messages GROUP BY agent_id",
                (cutoff_24h_ms,),
            )
            for agent_id, max_ms, total_cnt, cnt_24h in cur.fetchall():
                cid = canonical_agent_id(str(agent_id))
                if not cid:
                    continue
                per_agent[cid] = {
                    "max_ts": float(max_ms) / 1000.0 if max_ms is not None else None,
                    "total_msgs": int(total_cnt or 0),
                    "events_24h": int(cnt_24h or 0),
                }

            cur.execute(
                "SELECT agent_id, timestamp_ms, role FROM messages "
                "ORDER BY timestamp_ms DESC LIMIT 40"
            )
            for agent_id, ts_ms, role in cur.fetchall():
                cid = canonical_agent_id(str(agent_id))
                if not cid or ts_ms is None:
                    continue
                what = "Replied in chat" if role == "assistant" else "Received a message"
                recent_events.append((float(ts_ms) / 1000.0, cid, what))
        except Exception:
            return (False, {}, [])
        finally:
            if conn is not None:
                conn.close()

        return (True, per_agent, recent_events)


def load_clusters(path: Path) -> tuple[list[dict[str, str]], dict[str, str]]:
    if not path.exists():
        return ([{"id": "other", "name": "Other / unsorted", "color": "#94a3b8"}], {})
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_clusters = data.get("clusters", []) if isinstance(data, dict) else []
    clusters: list[dict[str, str]] = []
    bot_to_cluster: dict[str, str] = {}
    has_other = False
    for c in raw_clusters:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "other").strip().lower()
        cname = sanitize_cluster_name(c.get("name"))
        color = str(c.get("color") or "#94a3b8").strip()
        if not re.match(r"^#[0-9a-fA-F]{6}$", color):
            color = "#94a3b8"
        clusters.append({"id": cid, "name": cname, "color": color})
        if cid == "other":
            has_other = True
        for bid in c.get("ids") or []:
            if isinstance(bid, str) and len(bid) >= 8:
                bot_to_cluster[bid[:8].lower()] = cid
    if not has_other:
        clusters.append({"id": "other", "name": "Other / unsorted", "color": "#94a3b8"})
    return (clusters, bot_to_cluster)


def load_projects(
    projects_path: Path, published_path: Path, valid_bot_ids: set[str]
) -> tuple[list[dict[str, Any]], set[str], dict[str, list[str]]]:
    approved: set[str] = set()
    if published_path.exists():
        raw_pub = json.loads(published_path.read_text(encoding="utf-8"))
        if isinstance(raw_pub, list):
            for slug in raw_pub:
                if isinstance(slug, str) and slug.strip():
                    approved.add(slug.strip().lower())

    out_projects: list[dict[str, Any]] = []
    bot_projects: dict[str, list[str]] = {bid: [] for bid in valid_bot_ids}
    if projects_path.exists() and approved:
        raw = json.loads(projects_path.read_text(encoding="utf-8"))
        plist = raw.get("projects", []) if isinstance(raw, dict) else []
        for p in plist:
            if not isinstance(p, dict):
                continue
            slug = str(p.get("slug") or "").strip().lower()
            if slug not in approved:
                continue
            pname = sanitize_project_name(p.get("name"))
            pbots = sorted(
                {
                    str(bid)[:8].lower()
                    for bid in (p.get("bots") or [])
                    if isinstance(bid, str) and str(bid)[:8].lower() in valid_bot_ids
                }
            )
            out_projects.append({"slug": slug, "name": pname, "bots": pbots})
            for bid in pbots:
                bot_projects[bid].append(slug)

    return (out_projects, approved, bot_projects)


def safe_atomic_write(out_path: Path, content: str, forbidden_roots: list[Path]) -> None:
    if out_path.is_symlink():
        raise RuntimeError("Refusing to write to symlink OUT")
    if out_path.exists():
        st = os.lstat(str(out_path))
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError("Refusing to write to non-regular file OUT")
        if st.st_nlink > 1:
            raise RuntimeError("Refusing to write to hard-linked OUT")

    resolved_parent = out_path.parent.resolve()
    resolved_out = resolved_parent / out_path.name
    for root in forbidden_roots:
        try:
            rr = root.resolve()
            if resolved_out == rr or rr in resolved_out.parents:
                raise RuntimeError("Refusing to write OUT inside a source tree")
        except OSError:
            pass

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".status-", suffix=".tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, str(out_path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main() -> int:
    agents_root = Path(os.environ.get("BOT_MAP_AGENTS_ROOT", "/home/box/agent-data/agents"))
    index_db_env = os.environ.get("BOT_MAP_INDEX_DB")
    if index_db_env is None:
        # Unset -> run without chat overlay
        index_db_path: Optional[Path] = None
    elif index_db_env.strip() == "":
        index_db_path = None
    else:
        index_db_path = Path(index_db_env)

    clusters_path = Path(os.environ.get("BOT_MAP_CLUSTERS_JSON", "clusters.json"))
    projects_path = Path(os.environ.get("BOT_MAP_PROJECTS_JSON", "projects.json"))
    published_path = Path(
        os.environ.get("BOT_MAP_PUBLISHED_PROJECTS_JSON", "published_projects.json")
    )
    out_path = Path(os.environ.get("OUT", "state/status.json"))
    tz_name = os.environ.get("BOT_MAP_TZ", "Asia/Dubai")
    tz_abbr = os.environ.get("BOT_MAP_TZ_ABBR", "GST")
    workers = max(1, min(16, int(os.environ.get("BOT_MAP_WORKERS", "4"))))
    audit_tail_bytes = max(4096, int(os.environ.get("BOT_MAP_AUDIT_TAIL_BYTES", "300000")))

    tz = ZoneInfo(tz_name)
    now_dt = datetime.now(tz)
    now_ts = now_dt.timestamp()

    # 1. Discover agent directories
    if not agents_root.is_dir():
        print("error: agents root is not a directory", file=sys.stderr)
        return 1

    discovered: list[tuple[Path, str]] = []
    seen_canonical: set[str] = set()
    seen_pub: set[str] = set()
    try:
        entries = sorted(os.listdir(str(agents_root)))
    except OSError:
        print("error: unable to list agents root", file=sys.stderr)
        return 1

    for name in entries:
        full = agents_root / name
        if full.is_symlink() or not full.is_dir():
            continue
        cid = canonical_agent_id(name)
        if cid is None:
            continue
        if cid in seen_canonical:
            print("error: duplicate canonical agent ID detected; aborting publish", file=sys.stderr)
            return 1
        if cid[:8] in seen_pub:
            print("error: duplicate 8-char public agent ID detected; aborting publish", file=sys.stderr)
            return 1
        seen_canonical.add(cid)
        seen_pub.add(cid[:8])
        discovered.append((full, cid))

    # 2. Scan agents in parallel
    scanned: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [
            ex.submit(scan_single_agent, d, cid, audit_tail_bytes, now_ts)
            for d, cid in discovered
        ]
        for fut in futs:
            res = fut.result()
            if res is not None:
                scanned.append(res)

    if len(scanned) == 0:
        print("error: zero readable bots discovered; refusing to publish", file=sys.stderr)
        return 1

    # 3. Optional chat overlay (fail-closed if BOT_MAP_INDEX_DB was set and unreadable)
    chat_per_agent: dict[str, dict[str, Any]] = {}
    chat_ticker: list[tuple[float, str, str]] = []
    if index_db_path is not None:
        ok, chat_per_agent, chat_ticker = load_chat_overlay(index_db_path, now_ts)
        if not ok:
            print("error: chat index DB unreadable or unstable; refusing to publish", file=sys.stderr)
            return 1

    # 4. Load clusters and approved projects
    clusters, bot_to_cluster = load_clusters(clusters_path)
    valid_bot_ids = {b["id"] for b in scanned}
    projects, approved_slugs, bot_projects = load_projects(
        projects_path, published_path, valid_bot_ids
    )

    # 5. Merge activity and compute stats/ticker
    bots_out: list[dict[str, Any]] = []
    cid_to_meta: dict[str, tuple[str, str, str]] = {}
    all_ticker: list[tuple[float, str, str, str, str]] = []

    active_now = 0
    active_today = 0
    idle_cnt = 0
    total_routines = 0
    total_events_24h = 0

    for item in scanned:
        cid = item["canonical_id"]
        bid = item["id"]
        cluster_id = bot_to_cluster.get(bid, "other")
        chat = chat_per_agent.get(cid)

        latest_ts = item["latest_ts"]
        latest_doing = item["latest_doing"]
        events_24h = item["events_24h"]
        total_msgs = 0

        if chat is not None:
            total_msgs = chat["total_msgs"]
            events_24h += chat["events_24h"]
            if chat["max_ts"] is not None and (latest_ts is None or chat["max_ts"] > latest_ts):
                latest_ts = chat["max_ts"]
                latest_doing = "Active in chat"

        if latest_ts is not None:
            age_sec = max(0.0, now_ts - latest_ts)
            if age_sec < 600.0:
                status = "active"
                doing = latest_doing if latest_doing in ALLOWED_DOING else "Active in chat"
                active_now += 1
            elif age_sec < 86400.0:
                status = "recent"
                doing = latest_doing if (age_sec < 3600.0 and latest_doing in ALLOWED_DOING) else "Recently active"
                active_today += 1
            else:
                status = "idle"
                doing = "Idle" if age_sec > 7 * 86400.0 else "Standing by"
                idle_cnt += 1
            last_active_iso = datetime.fromtimestamp(latest_ts, tz=tz).isoformat(timespec="seconds")
        else:
            status = "idle"
            doing = "Standing by"
            idle_cnt += 1
            last_active_iso = None

        # Normalized activity score 10..100 for node sizing
        recency_pts = 45.0 if status == "active" else (25.0 if status == "recent" else 5.0)
        vol_pts = min(40.0, math.log1p(events_24h * 3 + total_msgs * 0.25) * 9.0)
        routine_pts = min(15.0, item["routines"] * 5.0)
        score = max(10, min(100, int(round(recency_pts + vol_pts + routine_pts))))

        total_routines += item["routines"]
        total_events_24h += events_24h

        bots_out.append({
            "id": bid,
            "name": item["name"],
            "role": item["role"],
            "cluster": cluster_id,
            "status": status,
            "last_active": last_active_iso,
            "doing": doing,
            "activity_score": score,
            "events_24h": events_24h,
            "routines": item["routines"],
            "projects": sorted(bot_projects.get(bid, [])),
        })
        cid_to_meta[cid] = (bid, item["name"], cluster_id)

        for ev_ts, ev_what in item["ticker_events"]:
            if ev_what in ALLOWED_TICKER_WHAT:
                all_ticker.append((ev_ts, bid, item["name"], cluster_id, ev_what))

    for ev_ts, cid, ev_what in chat_ticker:
        meta = cid_to_meta.get(cid)
        if meta is not None and ev_what in ALLOWED_TICKER_WHAT:
            bid, bname, bcluster = meta
            all_ticker.append((ev_ts, bid, bname, bcluster, ev_what))

    # Sort bots deterministically by cluster order, then name
    cluster_order = {c["id"]: i for i, c in enumerate(clusters)}
    bots_out.sort(key=lambda b: (cluster_order.get(b["cluster"], 999), b["name"].lower(), b["id"]))

    # Deduplicate and sort ticker newest-first, keep top 24
    all_ticker.sort(key=lambda x: x[0], reverse=True)
    ticker_out: list[dict[str, str]] = []
    seen_tick: set[tuple[int, str, str]] = set()
    for ev_ts, bid, bname, bcluster, ev_what in all_ticker:
        key = (int(ev_ts), bid, ev_what)
        if key in seen_tick:
            continue
        seen_tick.add(key)
        ticker_out.append({
            "at": datetime.fromtimestamp(ev_ts, tz=tz).isoformat(timespec="seconds"),
            "bot_id": bid,
            "bot_name": bname,
            "cluster": bcluster,
            "what": ev_what,
        })
        if len(ticker_out) >= 24:
            break

    feed = {
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "tz": tz_name,
        "tz_abbr": tz_abbr,
        "stats": {
            "total_bots": len(bots_out),
            "active_now": active_now,
            "active_today": active_today,
            "idle": idle_cnt,
            "total_routines": total_routines,
            "events_24h": total_events_24h,
        },
        "clusters": clusters,
        "bots": bots_out,
        "projects": projects,
        "ticker": ticker_out,
    }

    # 6. Fail-closed bot-count drop check against existing OUT
    if out_path.exists() and not out_path.is_symlink():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            prev_bots = prev.get("bots") if isinstance(prev, dict) else None
            if isinstance(prev_bots, list) and len(prev_bots) > 0:
                if len(bots_out) <= len(prev_bots) * 0.5:
                    print(
                        f"error: bot count dropped from {len(prev_bots)} to {len(bots_out)} (<=50%); refusing to publish",
                        file=sys.stderr,
                    )
                    return 1
        except Exception:
            pass

    # 7. Strict schema & privacy validation
    try:
        validate_feed_schema(feed, approved_project_slugs=approved_slugs)
    except ValueError as exc:
        print(f"error: schema validation failed: {exc}", file=sys.stderr)
        return 1

    # 8. Atomic write refusing symlinks, hard links, or paths inside source trees
    forbidden_roots = [agents_root]
    if index_db_path is not None:
        forbidden_roots.append(index_db_path.parent)
    payload = json.dumps(feed, ensure_ascii=False, indent=2) + "\n"
    safe_atomic_write(out_path, payload, forbidden_roots)

    if _noatime_fallbacks > 0:
        print(f"note: O_NOATIME fallback used {_noatime_fallbacks} times", file=sys.stderr)

    print(
        f"ok: generated {len(bots_out)} bots "
        f"(active={active_now}, recent={active_today}, idle={idle_cnt}, ticker={len(ticker_out)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
