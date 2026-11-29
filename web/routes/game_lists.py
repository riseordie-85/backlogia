# routes/game_lists.py
# "Playing" page (Now Playing / Up Next / Completed) plus quick collection actions:
# status changes from library cards, bulk add/remove, and a library search used
# by the "Add games" picker.

import json
import re
import sqlite3
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ..dependencies import get_db
from ..utils.filters import EXCLUDE_HIDDEN_FILTER
from ..utils.helpers import escape_like, group_games_by_igdb

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")

STATUSES = ("playing", "queue", "completed")
STATUS_LABELS = {"playing": "Now Playing", "queue": "Up Next", "completed": "Completed"}
STATUS_SETTING_KEY = "status_collections"

# Collection names that are recognized automatically for each status
STATUS_NAME_PATTERNS = {
    "playing": re.compile(r"\b(currently playing|now playing|playing)\b", re.I),
    "queue": re.compile(r"\b(queue|queued|up next|backlog|to play|next up)\b", re.I),
    "completed": re.compile(r"\b(completed|complete|finished|beaten|done)\b", re.I),
}


# ---------------------------------------------------------------------------
# Status collection mapping
# ---------------------------------------------------------------------------

def _all_collections(cursor):
    cursor.execute("SELECT id, name FROM collections ORDER BY name COLLATE NOCASE")
    return [{"id": r[0], "name": r[1]} for r in cursor.fetchall()]


def get_status_collections(conn):
    """Return {status: {"id", "name"} or None}, using the saved mapping or name matching."""
    _ensure_settings_table(conn)
    cursor = conn.cursor()
    collections = _all_collections(cursor)
    by_id = {c["id"]: c for c in collections}

    saved = {}
    cursor.execute("SELECT value FROM settings WHERE key = ?", (STATUS_SETTING_KEY,))
    row = cursor.fetchone()
    if row and row[0]:
        try:
            saved = json.loads(row[0]) or {}
        except (json.JSONDecodeError, TypeError):
            saved = {}

    result, used = {}, set()
    for status in STATUSES:
        cid = saved.get(status)
        if cid in by_id:
            result[status] = by_id[cid]
            used.add(cid)
        else:
            result[status] = None

    for status in STATUSES:
        if result[status] is None and saved.get(status) is None:
            for c in collections:
                if c["id"] not in used and STATUS_NAME_PATTERNS[status].search(c["name"]):
                    result[status] = c
                    used.add(c["id"])
                    break
    return result


def _ensure_settings_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)


def get_memberships(conn, game_ids=None):
    """Map game_id -> set of collection ids."""
    cursor = conn.cursor()
    if game_ids:
        placeholders = ",".join("?" * len(game_ids))
        cursor.execute(
            f"SELECT game_id, collection_id FROM collection_games WHERE game_id IN ({placeholders})",
            list(game_ids),
        )
    else:
        cursor.execute("SELECT game_id, collection_id FROM collection_games")
    result = {}
    for game_id, cid in cursor.fetchall():
        result.setdefault(game_id, set()).add(cid)
    return result


def group_collection_ids(grouped_games, memberships):
    """Attach a sorted list of collection ids to each grouped game (union across copies)."""
    for g in grouped_games:
        ids = set()
        for gid in g["game_ids"]:
            ids |= memberships.get(gid, set())
        g["collection_ids"] = sorted(ids)
    return grouped_games


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

def _status_games(conn, collection_id, order):
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT g.*, cg.added_at AS collection_added_at
        FROM collection_games cg
        JOIN games g ON cg.game_id = g.id
        WHERE cg.collection_id = ?
        ORDER BY cg.added_at {order}, g.name COLLATE NOCASE
    """, (collection_id,))
    games = _merge_same_titles(group_games_by_igdb(cursor.fetchall()))
    # group_games_by_igdb keeps first-seen order for IGDB groups but appends
    # unmatched games at the end - restore the collection order.
    def added(g):
        rows = g.get("_rows") or list(g.get("store_data", {}).values()) or [g["primary"]]
        dates = [d.get("collection_added_at") or "" for d in rows]
        return max(dates) if order == "DESC" else min(dates)
    games.sort(key=added, reverse=(order == "DESC"))
    for g in games:
        g["added_at"] = added(g)
        rows = g.get("_rows") or list(g.get("store_data", {}).values()) or [g["primary"]]
        hours = [r.get("playtime_hours") for r in rows if r.get("playtime_hours")]
        g["playtime"] = max(hours) if hours else None
    return games


@router.get("/playing", response_class=HTMLResponse)
def playing_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """Now Playing / Up Next / Completed board."""
    status_map = get_status_collections(conn)
    orders = {"playing": "DESC", "queue": "ASC", "completed": "DESC"}
    sections = []
    for status in STATUSES:
        coll = status_map[status]
        games = _status_games(conn, coll["id"], orders[status]) if coll else []
        sections.append({
            "status": status,
            "label": STATUS_LABELS[status],
            "collection": coll,
            "games": games,
        })
    return templates.TemplateResponse(
        request, "playing.html",
        {
            "request": request,
            "sections": sections,
            "status_map": status_map,
            "collections": _all_collections(conn.cursor()),
        },
    )


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

class StatusMapping(BaseModel):
    playing: Optional[int] = None
    queue: Optional[int] = None
    completed: Optional[int] = None


class StatusChange(BaseModel):
    game_ids: list[int]
    status: Optional[str] = None  # playing / queue / completed, or None to clear


class GameIds(BaseModel):
    game_ids: list[int]


@router.get("/api/status-collections", tags=["Collections"])
def api_get_status_collections(conn: sqlite3.Connection = Depends(get_db)):
    return {
        "statuses": get_status_collections(conn),
        "labels": STATUS_LABELS,
        "collections": _all_collections(conn.cursor()),
    }


@router.put("/api/status-collections", tags=["Collections"])
def api_set_status_collections(body: StatusMapping, conn: sqlite3.Connection = Depends(get_db)):
    mapping = body.model_dump()
    ids = [v for v in mapping.values() if v is not None]
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=400, detail="Each status needs its own collection")
    existing = {c["id"] for c in _all_collections(conn.cursor())}
    for v in ids:
        if v not in existing:
            raise HTTPException(status_code=404, detail="Collection not found")
    # 0 means "explicitly none" so name matching doesn't kick back in
    stored = {k: (v if v is not None else 0) for k, v in mapping.items()}
    _ensure_settings_table(conn)
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (STATUS_SETTING_KEY, json.dumps(stored)),
    )
    conn.commit()
    return {"success": True, "statuses": get_status_collections(conn)}


@router.post("/api/games/status", tags=["Collections"])
def api_set_game_status(body: StatusChange, conn: sqlite3.Connection = Depends(get_db)):
    """Move games to Playing / Up Next / Completed (removing them from the other two)."""
    if not body.game_ids:
        raise HTTPException(status_code=400, detail="No games given")
    if body.status is not None and body.status not in STATUSES:
        raise HTTPException(status_code=400, detail="Unknown status")

    status_map = get_status_collections(conn)
    target = status_map.get(body.status) if body.status else None
    if body.status and not target:
        raise HTTPException(
            status_code=400,
            detail=f"No collection is set for {STATUS_LABELS[body.status]} - pick one on the Playing page",
        )

    cursor = conn.cursor()
    status_ids = [c["id"] for c in status_map.values() if c]
    touched = set(status_ids)
    for gid in body.game_ids:
        for cid in status_ids:
            if not target or cid != target["id"]:
                cursor.execute(
                    "DELETE FROM collection_games WHERE collection_id = ? AND game_id = ?", (cid, gid)
                )
        if target:
            cursor.execute(
                "INSERT OR IGNORE INTO collection_games (collection_id, game_id) VALUES (?, ?)",
                (target["id"], gid),
            )
    if touched:
        placeholders = ",".join("?" * len(touched))
        cursor.execute(
            f"UPDATE collections SET updated_at = CURRENT_TIMESTAMP WHERE id IN ({placeholders})",
            list(touched),
        )
    conn.commit()

    memberships = get_memberships(conn, body.game_ids)
    ids = set()
    for gid in body.game_ids:
        ids |= memberships.get(gid, set())
    return {"success": True, "status": body.status, "collection_ids": sorted(ids)}


@router.post("/api/collections/{collection_id}/games/remove", tags=["Collections"])
def api_remove_games(collection_id: int, body: GameIds, conn: sqlite3.Connection = Depends(get_db)):
    """Remove several games (e.g. every store copy of one title) from a collection."""
    cursor = conn.cursor()
    removed = 0
    for gid in body.game_ids:
        cursor.execute(
            "DELETE FROM collection_games WHERE collection_id = ? AND game_id = ?", (collection_id, gid)
        )
        removed += cursor.rowcount
    cursor.execute("UPDATE collections SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (collection_id,))
    conn.commit()
    return {"success": True, "removed": removed}


@router.post("/api/collections/{collection_id}/games/add", tags=["Collections"])
def api_add_games(collection_id: int, body: GameIds, conn: sqlite3.Connection = Depends(get_db)):
    """Add several games to a collection."""
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM collections WHERE id = ?", (collection_id,))
    if not cursor.fetchone():
        raise HTTPException(status_code=404, detail="Collection not found")
    added = 0
    for gid in body.game_ids:
        cursor.execute(
            "INSERT OR IGNORE INTO collection_games (collection_id, game_id) "
            "SELECT ?, id FROM games WHERE id = ?", (collection_id, gid)
        )
        added += cursor.rowcount
    cursor.execute("UPDATE collections SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (collection_id,))
    conn.commit()
    return {"success": True, "added": added}


def _merge_same_titles(grouped):
    """Merge groups whose titles normalize the same (copies not matched to IGDB yet)."""
    from ..services.spreadsheet_import import normalize_title
    merged, order = {}, []
    for g in grouped:
        key = normalize_title(g["primary"].get("name") or "")
        if key in merged:
            m = merged[key]
            m["game_ids"] = m["game_ids"] + g["game_ids"]
            m["stores"] = m["stores"] + g["stores"]
            m["store_data"] = {**g.get("store_data", {}), **m.get("store_data", {})}
            m["_rows"] = m.get("_rows", list(m.get("store_data", {}).values())) + list(g.get("store_data", {}).values())
            if not (m["primary"].get("igdb_cover_url") or m["primary"].get("cover_image")):
                m["primary"] = g["primary"]
        else:
            merged[key] = dict(g)
            order.append(key)
    return [merged[k] for k in order]


@router.get("/api/library/genres", tags=["Games"])
def api_library_genres(conn: sqlite3.Connection = Depends(get_db)):
    """Genres in the library with how many games have each, most common first."""
    cursor = conn.cursor()
    cursor.execute(
        "SELECT COALESCE(genres_override, genres) FROM games "
        "WHERE COALESCE(genres_override, genres) IS NOT NULL" + EXCLUDE_HIDDEN_FILTER
    )
    counts = {}
    for (raw,) in cursor.fetchall():
        try:
            items = json.loads(raw) if raw else []
        except (json.JSONDecodeError, TypeError):
            continue
        for g in set(str(x).strip() for x in items if x):
            counts[g] = counts.get(g, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    return {"genres": [{"name": k, "count": v} for k, v in ordered]}


@router.get("/api/library/search", tags=["Games"])
def api_library_search(
    q: str = Query(default="", max_length=200),
    genre: list[str] = Query(default=[]),
    sort: str = Query(default="name", pattern="^(name|rating)$"),
    collection_id: int = 0,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=40, ge=1, le=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Search the library by name and/or genre; results are grouped across stores like the library page.

    With several genres, a game must have all of them.
    """
    q = q.strip()
    genres = [g.strip() for g in genre if g and g.strip()]
    if not q and not genres:
        return {"results": [], "total": 0}

    where, params = [], []
    if q:
        where.append("name LIKE ? ESCAPE '\\'")
        params.append(f"%{escape_like(q)}%")
    for g in genres:
        where.append("LOWER(COALESCE(genres_override, genres)) LIKE ? ESCAPE '\\'")
        params.append(f'%"{escape_like(g.lower())}"%')

    cursor = conn.cursor()
    cursor.execute(
        "SELECT * FROM games WHERE " + " AND ".join(where) + EXCLUDE_HIDDEN_FILTER +
        " ORDER BY name COLLATE NOCASE",
        params,
    )
    grouped = _merge_same_titles(group_games_by_igdb(cursor.fetchall()))

    def rating_of(g):
        p = g["primary"]
        return p.get("total_rating") or p.get("average_rating") or p.get("igdb_rating") or p.get("aggregated_rating")

    ql = q.lower()

    def sort_key(g):
        name = (g["primary"].get("name") or "").lower()
        match = (0 if name == ql else 1 if name.startswith(ql) else 2) if q else 0
        if sort == "rating":
            r = rating_of(g)
            return (match, r is None, -(r or 0), name)
        return (match, name)

    grouped.sort(key=sort_key)
    total = len(grouped)
    grouped = grouped[offset:offset + limit]

    all_ids = [gid for g in grouped for gid in g["game_ids"]]
    memberships = get_memberships(conn, all_ids) if all_ids else {}
    results = []
    for g in grouped:
        p = g["primary"]
        cids = set()
        for gid in g["game_ids"]:
            cids |= memberships.get(gid, set())
        try:
            game_genres = json.loads(p.get("genres_override") or p.get("genres") or "[]")
        except (json.JSONDecodeError, TypeError):
            game_genres = []
        rating = rating_of(g)
        results.append({
            "game_ids": g["game_ids"],
            "name": p.get("name"),
            "cover": p.get("cover_url_override") or p.get("igdb_cover_url") or p.get("cover_image"),
            "stores": g["stores"],
            "genres": game_genres[:4],
            "rating": round(rating) if rating else None,
            "in_collection": bool(collection_id) and collection_id in cids,
            "collection_ids": sorted(cids),
        })
    return {"results": results, "total": total, "offset": offset}
