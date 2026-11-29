"""Tests for the Playing page lists (Now Playing / Up Next / Completed) and collection helpers."""

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web.dependencies import get_db
from web.routes import game_lists


@pytest.fixture()
def client(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE games (id INTEGER PRIMARY KEY, name TEXT, store TEXT, store_id TEXT,
            igdb_id INTEGER, igdb_cover_url TEXT, cover_image TEXT, cover_url_override TEXT,
            playtime_hours REAL, extra_data TEXT, hidden BOOLEAN DEFAULT 0, removed BOOLEAN DEFAULT 0);
        CREATE TABLE collections (id INTEGER PRIMARY KEY, name TEXT, description TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE collection_games (collection_id INTEGER, game_id INTEGER,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (collection_id, game_id));
        INSERT INTO games (id, name, store, store_id) VALUES
            (1, 'Hades', 'steam', '1145360'), (2, 'Hades', 'nintendo', 'xl-a'), (3, 'Celeste', 'steam', '504230');
        INSERT INTO collections (id, name) VALUES (1, 'Currently Playing'), (2, 'Queue'), (3, 'Completed'), (4, 'Couch Co-op');
    """)
    conn.commit()
    conn.close()

    app = FastAPI()
    app.include_router(game_lists.router)

    def _db():
        c = sqlite3.connect(db, check_same_thread=False)
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


def test_status_collections_detected_by_name(client):
    s = client.get("/api/status-collections").json()["statuses"]
    assert (s["playing"]["id"], s["queue"]["id"], s["completed"]["id"]) == (1, 2, 3)


def test_status_moves_between_lists(client):
    r = client.post("/api/games/status", json={"game_ids": [1, 2], "status": "queue"}).json()
    assert r["collection_ids"] == [2]
    r = client.post("/api/games/status", json={"game_ids": [1, 2], "status": "playing"}).json()
    assert r["collection_ids"] == [1]
    r = client.post("/api/games/status", json={"game_ids": [1, 2], "status": None}).json()
    assert r["collection_ids"] == []


def test_status_keeps_other_collections(client):
    client.post("/api/collections/4/games/add", json={"game_ids": [3]})
    r = client.post("/api/games/status", json={"game_ids": [3], "status": "completed"}).json()
    assert r["collection_ids"] == [3, 4]


def test_mapping_override(client):
    assert client.put("/api/status-collections", json={"playing": 4, "queue": 2, "completed": 3}).status_code == 200
    s = client.get("/api/status-collections").json()["statuses"]
    assert s["playing"]["id"] == 4
    assert client.put("/api/status-collections", json={"playing": 2, "queue": 2}).status_code == 400


def test_search_merges_store_copies(client):
    client.post("/api/collections/4/games/add", json={"game_ids": [2]})
    res = client.get("/api/library/search", params={"q": "had", "collection_id": 4}).json()["results"]
    assert len(res) == 1
    assert sorted(res[0]["game_ids"]) == [1, 2] and res[0]["in_collection"]


def test_bulk_remove(client):
    client.post("/api/collections/4/games/add", json={"game_ids": [1, 2]})
    assert client.post("/api/collections/4/games/remove", json={"game_ids": [1, 2]}).json()["removed"] == 2
