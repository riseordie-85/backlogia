# routes/add_game.py
# Add a single game by hand: search IGDB, pick a store/platform, optionally put it
# straight onto Now Playing / Up Next / Completed or into collections.

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from ..dependencies import get_db
from ..services.spreadsheet_import import IMPORT_STORES, normalize_title
from .game_lists import (
    STATUSES, _all_collections, get_status_collections,
)

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")

STORE_ICONS = {
    "steam": "steam-100.png", "epic": "epic-100.png", "gog": "gog-48.png", "itch": "itch-90.png",
    "humble": "humble-96.png", "battlenet": "battlenet-100.png", "amazon": "amazon-120.png",
    "ea": "ea-256.png", "xbox": "xbox-100.png", "ubisoft": "ubisoft-96.png", "local": "local-96.png",
    "nintendo": "nintendo-96.png", "playstation": "playstation-96.png", "other": "spreadsheet-96.png",
}


EDITION_SUFFIX = re.compile(
    r"\s*[-–—:+]?\s*(Nintendo Switch(?:\s*2)? Edition|PS[45] Edition|for (?:Xbox|Nintendo Switch|PS[45]))\b.*$",
    re.IGNORECASE,
)


def dupe_key(name):
    """Title key for duplicate checks; ignores console-edition suffixes."""
    return normalize_title(EDITION_SUFFIX.sub("", name or ""))


def _igdb_image(url, size):
    if not url:
        return None
    url = url.replace("t_thumb", size)
    return "https:" + url if url.startswith("//") else url


@router.get("/add-game", response_class=HTMLResponse)
def add_game_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    from ..services.settings import get_igdb_credentials
    creds = get_igdb_credentials() or {}
    return templates.TemplateResponse(
        request, "add_game.html",
        {
            "request": request,
            "stores": IMPORT_STORES,
            "store_icons": STORE_ICONS,
            "status_map": get_status_collections(conn),
            "collections": _all_collections(conn.cursor()),
            "igdb_ready": bool(creds.get("client_id") and creds.get("client_secret")),
        },
    )


@router.get("/api/igdb/search", tags=["Games"])
def igdb_search(q: str = Query(..., min_length=1, max_length=120)):
    """Search IGDB for the Add game page."""
    from ..services.igdb_sync import IGDBClient

    term = re.sub(r'["\\]', " ", q).strip()
    if not term:
        return {"results": []}
    try:
        client = IGDBClient()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Couldn't reach IGDB: {e}")

    body = f'''
        search "{term}";
        fields id, name, first_release_date, total_rating, summary,
               cover.url, platforms.name, platforms.abbreviation, genres.name;
        limit 15;
    '''
    rows = client._request("games", body) or []
    results = []
    for g in rows:
        year = None
        if g.get("first_release_date"):
            from datetime import datetime, timezone
            year = datetime.fromtimestamp(g["first_release_date"], tz=timezone.utc).year
        results.append({
            "igdb_id": g["id"],
            "name": g.get("name"),
            "year": year,
            "rating": round(g["total_rating"]) if g.get("total_rating") else None,
            "summary": g.get("summary"),
            "cover": _igdb_image((g.get("cover") or {}).get("url"), "t_cover_big"),
            "platforms": [p.get("abbreviation") or p.get("name") for p in g.get("platforms", []) if p],
            "platform_names": [p.get("name") for p in g.get("platforms", []) if p.get("name")],
            "genres": [x["name"] for x in g.get("genres", []) if x.get("name")],
        })
    return {"results": results}


class ManualGame(BaseModel):
    name: str = Field(..., min_length=1, max_length=300)
    store: str = "other"
    platform: Optional[str] = Field(default=None, max_length=100)
    format: Optional[str] = Field(default=None, pattern="^(digital|physical)$")
    igdb_id: Optional[int] = None
    release_date: Optional[str] = Field(default=None, max_length=20)
    genres: list[str] = []
    playtime_hours: Optional[float] = Field(default=None, ge=0, le=100000)
    cover_url: Optional[str] = Field(default=None, max_length=1000)
    status: Optional[str] = None
    collection_ids: list[int] = []
    force: bool = False


@router.post("/api/games/manual", tags=["Games"])
def add_manual_game(body: ManualGame, conn: sqlite3.Connection = Depends(get_db)):
    """Create a game entry by hand (optionally matched to IGDB)."""
    name = body.name.strip()
    if body.store not in IMPORT_STORES:
        raise HTTPException(status_code=400, detail="Unknown store")
    if body.status is not None and body.status not in STATUSES:
        raise HTTPException(status_code=400, detail="Unknown list")
    cover = (body.cover_url or "").strip() or None
    if cover and not re.match(r"^https?://", cover):
        raise HTTPException(status_code=400, detail="Cover image must be a web address (http or https)")

    cursor = conn.cursor()

    # Warn about duplicates on the same store
    if not body.force:
        key = dupe_key(name)
        cursor.execute(
            "SELECT id, name, igdb_id FROM games WHERE store = ? AND (removed IS NULL OR removed = 0)",
            (body.store,),
        )
        for gid, existing, existing_igdb in cursor.fetchall():
            if dupe_key(existing) == key or (body.igdb_id and existing_igdb == body.igdb_id):
                raise HTTPException(status_code=409, detail={
                    "message": f"{existing} is already in your library on {IMPORT_STORES[body.store]}",
                    "game_id": gid,
                })

    extra = {
        "source": "manual",
        "name": name,
        "platform": body.platform,
        "format": body.format,
    }
    cursor.execute(
        """INSERT INTO games (name, store, store_id, genres, cover_image, supported_platforms,
                              release_date, playtime_hours, extra_data, removed, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, CURRENT_TIMESTAMP)""",
        (
            name, body.store, "manual-" + uuid.uuid4().hex[:12],
            json.dumps(body.genres) if body.genres else None,
            cover,
            json.dumps([body.platform]) if body.platform else None,
            body.release_date or None,
            body.playtime_hours,
            json.dumps(extra),
        ),
    )
    game_id = cursor.lastrowid
    conn.commit()

    igdb_message = None
    if body.igdb_id:
        from .api_metadata import UpdateIgdbRequest, update_igdb
        try:
            igdb_message = update_igdb(game_id, UpdateIgdbRequest(igdb_id=body.igdb_id), conn)["message"]
        except HTTPException:
            igdb_message = ("Saved, but IGDB details couldn't be loaded right now - "
                            "run Sync Missing Metadata in Settings later")

    if body.status:
        target = get_status_collections(conn).get(body.status)
        if target:
            cursor.execute(
                "INSERT OR IGNORE INTO collection_games (collection_id, game_id) VALUES (?, ?)",
                (target["id"], game_id),
            )
    for cid in body.collection_ids:
        cursor.execute(
            "INSERT OR IGNORE INTO collection_games (collection_id, game_id) "
            "SELECT id, ? FROM collections WHERE id = ?",
            (game_id, cid),
        )
    conn.commit()

    return {"success": True, "game_id": game_id, "name": name, "igdb_message": igdb_message}

