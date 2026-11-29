"""Tests for the spreadsheet (xlsx/csv) importer."""

import io
import json
import sqlite3

from openpyxl import Workbook

from web.services.spreadsheet_import import (
    import_spreadsheet, normalize_title, preview_spreadsheet,
)
from web.utils.helpers import get_store_url


def _schema(conn):
    conn.execute("""
        CREATE TABLE games (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, store TEXT NOT NULL,
            store_id TEXT, genres TEXT, cover_image TEXT, background_image TEXT,
            supported_platforms TEXT, release_date TEXT, playtime_hours REAL,
            extra_data TEXT, removed BOOLEAN DEFAULT 0, updated_at TIMESTAMP,
            UNIQUE(store, store_id))
    """)


def _workbook():
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "My games"
    ps = wb.create_sheet("PlayStation Games")
    ps.append(["#", "Title", "Platform", "Type", "In Library", "Store Page"])
    ps.append([1, "Hogwarts Legacy", "PS4", "Game", "Yes",
               '=HYPERLINK("https://store.playstation.com/en-us/product/ABC","Open")'])
    ps.append([2, "Hogwarts Legacy", "PS5", "Game", "Yes", None])
    ps.append([3, "Netflix", "PS4", "App", "Yes", None])
    ps.append([4, "Unicorn Overlord", "PS5", "Game", "No — played only", None])
    sw = wb.create_sheet("Virtual Game Cards")
    sw.append(["#", "Title", "Loaded On"])
    sw.append([1, "Metroid Dread", "Not loaded"])
    sw.append([2, "Sea of Stars™", "Switch 2"])
    sw.append([3, "Sea of Stars", "Switch 2"])
    st = wb.create_sheet("Steam Games")
    st.append(["Name", "Hours Played", "App ID"])
    st.append(["Portal 2", 41.3, 620])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_normalize_title_groups_variants():
    assert normalize_title("Sea of Stars™") == normalize_title("Sea of Stars")
    assert normalize_title("Aliens: Fireteam Elite (PS4)") == normalize_title("Aliens: Fireteam Elite (PS5)")


def test_preview_detects_sheets_and_stores():
    data = preview_spreadsheet(_workbook(), "library.xlsx")
    sheets = {s["name"]: s for s in data["sheets"]}
    assert not sheets["Summary"]["importable"]
    assert sheets["PlayStation Games"]["suggested_store"] == "playstation"
    assert sheets["Virtual Game Cards"]["suggested_store"] == "nintendo"
    assert sheets["Virtual Game Cards"]["unique_titles"] == 2
    assert "playtime" in sheets["Steam Games"]["detected_columns"]


def test_import_groups_skips_and_links():
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    result = import_spreadsheet(conn, _workbook(), "library.xlsx", {
        "PlayStation Games": "playstation",
        "Virtual Game Cards": "nintendo",
        "Steam Games": "steam",
    })
    counts = {s["name"]: s["imported"] for s in result["sheets"]}
    assert counts == {"PlayStation Games": 1, "Virtual Game Cards": 2, "Steam Games": 1}

    name, platforms, extra = conn.execute(
        "SELECT name, supported_platforms, extra_data FROM games WHERE store='playstation'").fetchone()
    assert name == "Hogwarts Legacy"
    assert json.loads(platforms) == ["PS4", "PS5"]
    assert get_store_url("playstation", "xl-x", extra) == "https://store.playstation.com/en-us/product/ABC"

    sid, hours, cover = conn.execute(
        "SELECT store_id, playtime_hours, cover_image FROM games WHERE store='steam'").fetchone()
    assert sid == "620" and hours == 41.3 and "620" in cover

    # Re-importing updates in place instead of duplicating
    import_spreadsheet(conn, _workbook(), "library.xlsx", {"Virtual Game Cards": "nintendo"})
    assert conn.execute("SELECT COUNT(*) FROM games WHERE store='nintendo'").fetchone()[0] == 2


def test_csv_import():
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    csv_bytes = "Title,Genre,Release Date\nCeleste,Platformer,2018-01-25\n".encode()
    result = import_spreadsheet(conn, csv_bytes, "switch.csv", {"switch": "nintendo"})
    assert result["total"] == 1
    genres, release = conn.execute("SELECT genres, release_date FROM games").fetchone()
    assert json.loads(genres) == ["Platformer"] and release == "2018-01-25"
