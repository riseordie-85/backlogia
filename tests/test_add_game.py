"""Tests for adding a game by hand."""

import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web.dependencies import get_db
from web.routes import add_game, game_lists
from web.utils.helpers import get_store_url


@pytest.fixture()
def client(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE games (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, store TEXT, store_id TEXT,
            igdb_id INTEGER, igdb_cover_url TEXT, cover_image TEXT, cover_url_override TEXT, genres TEXT,
            genres_override TEXT, supported_platforms TEXT, release_date TEXT, playtime_hours REAL,
            extra_data TEXT, hidden BOOLEAN DEFAULT 0, removed BOOLEAN DEFAULT 0, updated_at TIMESTAMP,
            UNIQUE(store, store_id));
        CREATE TABLE collections (id INTEGER PRIMARY KEY, name TEXT, description TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE collection_games (collection_id INTEGER, game_id INTEGER,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (collection_id, game_id));
        INSERT INTO games (name, store, store_id) VALUES ('Metroid Dread', 'nintendo', 'xl-1');
        INSERT INTO collections (id, name) VALUES (1, 'Currently Playing'), (2, 'Queue'), (3, 'Completed'), (4, 'Couch Co-op');
    """)
    conn.commit()
    conn.close()

    app = FastAPI()
    app.include_router(add_game.router)
    app.include_router(game_lists.router)

    def _db():
        c = sqlite3.connect(db, check_same_thread=False)
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()

    app.dependency_overrides[get_db] = _db
    client = TestClient(app)
    client.db_path = db
    return client


def _row(client, game_id):
    c = sqlite3.connect(client.db_path)
    c.row_factory = sqlite3.Row
    return dict(c.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone())


def test_manual_add_with_list_and_collections(client):
    res = client.post("/api/games/manual", json={
        "name": "Pokémon Legends: Z-A", "store": "nintendo", "platform": "Nintendo Switch 2",
        "format": "physical", "playtime_hours": 12.5, "genres": ["RPG"], "release_date": "2025-10-16",
        "cover_url": "https://example.com/c.jpg", "status": "playing", "collection_ids": [4],
    })
    assert res.status_code == 200, res.text
    gid = res.json()["game_id"]
    row = _row(client, gid)
    assert row["store_id"].startswith("manual-") and row["playtime_hours"] == 12.5
    assert json.loads(row["supported_platforms"]) == ["Nintendo Switch 2"]
    assert json.loads(row["extra_data"])["format"] == "physical"
    assert row["cover_image"] == "https://example.com/c.jpg"
    statuses = client.get("/api/status-collections").json()["statuses"]
    assert statuses["playing"]["id"] == 1
    c = sqlite3.connect(client.db_path)
    assert sorted(r[0] for r in c.execute("SELECT collection_id FROM collection_games WHERE game_id = ?", (gid,))) == [1, 4]
    assert "nintendo.com" in get_store_url("nintendo", row["store_id"], row["extra_data"])


def test_duplicate_warning_and_force(client):
    res = client.post("/api/games/manual", json={"name": "Metroid Dread™", "store": "nintendo"})
    assert res.status_code == 409 and res.json()["detail"]["game_id"] == 1
    # Console edition suffixes don't hide a duplicate
    client.post("/api/games/manual", json={"name": "Hollow Knight – Nintendo Switch 2 Edition", "store": "nintendo", "force": True})
    assert client.post("/api/games/manual", json={"name": "Hollow Knight", "store": "nintendo"}).status_code == 409
    # Same title on another store is fine
    assert client.post("/api/games/manual", json={"name": "Metroid Dread", "store": "other"}).status_code == 200
    assert client.post("/api/games/manual", json={"name": "Metroid Dread", "store": "nintendo", "force": True}).status_code == 200


def test_rejects_bad_input(client):
    assert client.post("/api/games/manual", json={"name": "X", "store": "dreamcast"}).status_code == 400
    assert client.post("/api/games/manual", json={"name": "X", "cover_url": "javascript:alert(1)"}).status_code == 400
    assert client.post("/api/games/manual", json={"name": "", "store": "other"}).status_code == 422


def test_igdb_failure_still_saves(client, monkeypatch):
    from web.routes import api_metadata
    from fastapi import HTTPException

    def boom(game_id, body, conn):
        raise HTTPException(status_code=400, detail="IGDB credentials not configured")
    monkeypatch.setattr(api_metadata, "update_igdb", boom)
    res = client.post("/api/games/manual", json={"name": "Hades II", "store": "steam", "igdb_id": 123})
    assert res.status_code == 200 and res.json()["igdb_message"].startswith("Saved, but")
