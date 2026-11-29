# spreadsheet_import.py
# Import games from an Excel workbook (.xlsx) or CSV file.
#
# Useful for stores Backlogia can't sync directly (Nintendo, PlayStation, ...)
# or for any hand-maintained list. Each sheet is mapped to a store; rows are
# grouped by title so the same game listed twice (e.g. PS4 + PS5 versions)
# becomes a single library entry.

import csv
import hashlib
import io
import json
import re
from datetime import date, datetime

# Stores the importer can assign a sheet to: value -> display label
IMPORT_STORES = {
    "nintendo": "Nintendo",
    "playstation": "PlayStation",
    "xbox": "Xbox",
    "steam": "Steam",
    "gog": "GOG",
    "epic": "Epic Games",
    "ea": "EA",
    "ubisoft": "Ubisoft",
    "battlenet": "Battle.net",
    "amazon": "Amazon Games",
    "itch": "itch.io",
    "humble": "Humble Bundle",
    "other": "Other",
}

# Header aliases (lower-cased, punctuation stripped)
TITLE_HEADERS = ["title", "name", "game", "game title", "game name"]
PLAYTIME_HEADERS = ["hours played", "playtime", "play time", "hours", "playtime hours", "time played"]
RELEASE_HEADERS = ["release date", "released", "release"]
GENRE_HEADERS = ["genre", "genres"]
PLATFORM_HEADERS = ["platform", "platforms", "system", "console"]
ID_HEADERS = ["app id", "appid", "product id", "store id", "id"]
LAST_PLAYED_HEADERS = ["last played", "last played date"]
TYPE_HEADERS = ["type"]
OWNED_HEADERS = ["in library", "owned"]

# Row "Type" values that are not games
NON_GAME_TYPES = {"app", "apps", "demo", "demo / beta", "beta", "extra", "extras", "video", "application"}

# Sheet-name keywords used to suggest a store
SHEET_STORE_HINTS = [
    ("nintendo", ["nintendo", "switch", "virtual game card", "eshop"]),
    ("playstation", ["playstation", "ps5", "ps4", "psn", "sony"]),
    ("xbox", ["xbox", "game pass", "microsoft"]),
    ("steam", ["steam"]),
    ("gog", ["gog"]),
    ("epic", ["epic"]),
    ("ea", ["ea app", "origin"]),
    ("ubisoft", ["ubisoft", "uplay"]),
    ("battlenet", ["battle.net", "battlenet", "blizzard"]),
    ("amazon", ["amazon", "prime gaming"]),
    ("itch", ["itch"]),
    ("humble", ["humble"]),
]

MAX_FILE_BYTES = 20 * 1024 * 1024
HYPERLINK_RE = re.compile(r'HYPERLINK\(\s*"([^"]+)"', re.IGNORECASE)


def _norm_header(value):
    if value is None:
        return ""
    s = str(value).strip().lower()
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"[^a-z0-9 /%.]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _find_col(headers, aliases):
    """Return the index of the first header matching one of the aliases."""
    normed = [_norm_header(h) for h in headers]
    for alias in aliases:
        if alias in normed:
            return normed.index(alias)
    return None


def normalize_title(title):
    """Normalize a title for grouping duplicates (PS4/PS5 copies, etc.)."""
    s = str(title).lower()
    s = re.sub(r"[™®©℠]", "", s)
    s = re.sub(r"\((ps4|ps5|xbox one|xbox series x\|s|switch|nintendo switch)\)", "", s)
    s = s.replace("’", "'").replace("–", "-").replace("—", "-")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def suggest_store(sheet_name):
    lowered = sheet_name.lower()
    for store, hints in SHEET_STORE_HINTS:
        if any(h in lowered for h in hints):
            return store
    return "other"


def _jsonable(value):
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _to_date_string(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%b %d, %Y", "%B %d, %Y", "%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s or None


def _to_float(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Reading files
# ---------------------------------------------------------------------------

def _read_xlsx(data):
    from openpyxl import load_workbook

    wb_values = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    wb_formulas = load_workbook(io.BytesIO(data), data_only=False, read_only=True)
    sheets = []
    for ws in wb_values.worksheets:
        values = [list(r) for r in ws.iter_rows(values_only=True)]
        try:
            fws = wb_formulas[ws.title]
            formulas = [list(r) for r in fws.iter_rows(values_only=True)]
        except KeyError:
            formulas = []
        sheets.append((ws.title, values, formulas))
    wb_values.close()
    wb_formulas.close()
    return sheets


def _read_csv(data, filename):
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(text), dialect)]
    name = re.sub(r"\.[^.]+$", "", filename or "CSV")
    return [(name, rows, [])]


def _locate_table(values):
    """Find the header row (within the first 15 rows) that has a title column."""
    for idx, row in enumerate(values[:15]):
        if _find_col(row, TITLE_HEADERS) is not None:
            return idx
    return None


def read_spreadsheet(data, filename):
    """Parse a workbook/CSV into a list of sheet tables.

    Returns a list of dicts: {name, headers, rows, links} where rows are lists of
    raw cell values and links holds any URL found in a HYPERLINK formula per row.
    """
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("File is too large (20 MB max)")

    lower = (filename or "").lower()
    if lower.endswith(".csv") or lower.endswith(".tsv") or lower.endswith(".txt"):
        raw_sheets = _read_csv(data, filename)
    elif lower.endswith(".xlsx") or lower.endswith(".xlsm"):
        raw_sheets = _read_xlsx(data)
    else:
        raise ValueError("Unsupported file type. Use .xlsx or .csv")

    tables = []
    for name, values, formulas in raw_sheets:
        header_idx = _locate_table(values)
        if header_idx is None:
            tables.append({"name": name, "headers": [], "rows": [], "links": []})
            continue
        headers = [("" if h is None else str(h).strip()) for h in values[header_idx]]
        rows, links = [], []
        for offset, row in enumerate(values[header_idx + 1:], start=header_idx + 1):
            if row is None or all(v is None or str(v).strip() == "" for v in row):
                continue
            row = list(row) + [None] * (len(headers) - len(row))
            rows.append(row[: len(headers)])
            url = None
            if offset < len(formulas):
                for cell in formulas[offset] or []:
                    if isinstance(cell, str) and cell.startswith("="):
                        m = HYPERLINK_RE.search(cell)
                        if m:
                            url = m.group(1)
                            break
            links.append(url)
        tables.append({"name": name, "headers": headers, "rows": rows, "links": links})
    return tables


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------

def _row_is_skipped(row, cols, skip_non_games, skip_not_owned):
    if skip_non_games and cols["type"] is not None:
        t = row[cols["type"]]
        if t is not None and str(t).strip().lower() in NON_GAME_TYPES:
            return True
    if skip_not_owned and cols["owned"] is not None:
        v = row[cols["owned"]]
        if v is not None and str(v).strip().lower().startswith("no"):
            return True
    return False


def _columns(headers):
    return {
        "title": _find_col(headers, TITLE_HEADERS),
        "playtime": _find_col(headers, PLAYTIME_HEADERS),
        "release": _find_col(headers, RELEASE_HEADERS),
        "genre": _find_col(headers, GENRE_HEADERS),
        "platform": _find_col(headers, PLATFORM_HEADERS),
        "id": _find_col(headers, ID_HEADERS),
        "last_played": _find_col(headers, LAST_PLAYED_HEADERS),
        "type": _find_col(headers, TYPE_HEADERS),
        "owned": _find_col(headers, OWNED_HEADERS),
    }


def preview_spreadsheet(data, filename):
    """Summarize each sheet so the user can map it to a store."""
    tables = read_spreadsheet(data, filename)
    sheets = []
    for t in tables:
        cols = _columns(t["headers"]) if t["headers"] else None
        importable = bool(cols and cols["title"] is not None and t["rows"])
        titles = []
        unique = set()
        if importable:
            for row in t["rows"]:
                title = row[cols["title"]]
                if title is None or str(title).strip() == "":
                    continue
                key = normalize_title(title)
                if key not in unique and len(titles) < 5:
                    titles.append(str(title).strip())
                unique.add(key)
        detected = []
        if cols:
            labels = {"playtime": "playtime", "release": "release date", "genre": "genre",
                      "platform": "platform", "id": "store ID", "last_played": "last played"}
            detected = [label for key, label in labels.items() if cols[key] is not None]
        sheets.append({
            "name": t["name"],
            "importable": importable,
            "rows": len(t["rows"]),
            "unique_titles": len(unique),
            "sample_titles": titles,
            "detected_columns": detected,
            "has_type_column": bool(cols and cols["type"] is not None),
            "has_owned_column": bool(cols and cols["owned"] is not None),
            "suggested_store": suggest_store(t["name"]),
        })
    return {"filename": filename, "sheets": sheets, "stores": IMPORT_STORES}


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def _build_entries(table, store, skip_non_games, skip_not_owned):
    """Group a sheet's rows into one entry per unique title."""
    headers = table["headers"]
    cols = _columns(headers)
    entries = {}
    skipped = 0
    for row, link in zip(table["rows"], table["links"]):
        title = row[cols["title"]]
        if title is None or str(title).strip() == "":
            continue
        if _row_is_skipped(row, cols, skip_non_games, skip_not_owned):
            skipped += 1
            continue
        title = str(title).strip()
        key = normalize_title(title)
        if not key:
            continue
        # Stores with real IDs (Steam app IDs, GOG product IDs) group by ID instead of title
        if store in ("steam", "gog") and cols["id"] is not None and row[cols["id"]] not in (None, ""):
            key = "id:" + str(row[cols["id"]]).strip().rstrip("0").rstrip(".") if isinstance(row[cols["id"]], float) else "id:" + str(row[cols["id"]]).strip()
        e = entries.get(key)
        if e is None:
            e = entries[key] = {
                "name": re.sub(r"\s*\((PS4|PS5)\)\s*$", "", title),
                "playtime": None,
                "release": None,
                "genres": [],
                "platforms": [],
                "store_id": None,
                "url": None,
                "last_played": None,
                "rows": [],
            }
        if cols["playtime"] is not None:
            hours = _to_float(row[cols["playtime"]])
            if hours is not None:
                e["playtime"] = round((e["playtime"] or 0) + hours, 2)
        if cols["release"] is not None and not e["release"]:
            e["release"] = _to_date_string(row[cols["release"]])
        if cols["genre"] is not None and row[cols["genre"]]:
            for g in re.split(r"[,;/]", str(row[cols["genre"]])):
                g = g.strip()
                if g and g not in e["genres"]:
                    e["genres"].append(g)
        if cols["platform"] is not None and row[cols["platform"]]:
            p = str(row[cols["platform"]]).strip()
            if p and p not in e["platforms"]:
                e["platforms"].append(p)
        if cols["id"] is not None and row[cols["id"]] not in (None, "") and not e["store_id"]:
            sid = row[cols["id"]]
            if isinstance(sid, float) and sid.is_integer():
                sid = int(sid)
            e["store_id"] = str(sid).strip()
        if cols["last_played"] is not None:
            lp = _to_date_string(row[cols["last_played"]])
            if lp and (not e["last_played"] or lp > e["last_played"]):
                e["last_played"] = lp
        if link and not e["url"]:
            e["url"] = link
        e["rows"].append({headers[i] or f"Column {i + 1}": _jsonable(v)
                          for i, v in enumerate(row) if v not in (None, "") and headers[i] != ""})

    # Stable ids for rows without a real store ID
    for key, e in entries.items():
        if not e["store_id"] or store not in ("steam", "gog"):
            e["store_id"] = "xl-" + hashlib.sha1(f"{store}|{key}".encode()).hexdigest()[:16]
    return list(entries.values()), skipped


def import_spreadsheet(conn, data, filename, mapping, skip_non_games=True,
                       skip_not_owned=True, remove_missing=False):
    """Import the selected sheets.

    mapping: {sheet_name: store} for each sheet to import.
    Returns {"sheets": [{name, store, imported, skipped, removed}], "total": n}.
    """
    tables = {t["name"]: t for t in read_spreadsheet(data, filename)}
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    results = []
    total = 0

    for sheet_name, store in mapping.items():
        if store not in IMPORT_STORES:
            raise ValueError(f"Unknown store '{store}'")
        table = tables.get(sheet_name)
        if not table or not table["headers"] or _find_col(table["headers"], TITLE_HEADERS) is None:
            results.append({"name": sheet_name, "store": store, "imported": 0, "skipped": 0,
                            "removed": 0, "error": "No title column found"})
            continue

        entries, skipped = _build_entries(table, store, skip_non_games, skip_not_owned)
        seen = set()
        for e in entries:
            cover = background = None
            if store == "steam" and e["store_id"].isdigit():
                cover = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{e['store_id']}/library_600x900_2x.jpg"
                background = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{e['store_id']}/library_hero.jpg"
            extra = {
                "source": "spreadsheet",
                "import_file": filename,
                "import_sheet": sheet_name,
                "imported_at": now,
                "store_url": e["url"],
                "last_played": e["last_played"],
                "rows": e["rows"],
            }
            cursor.execute("""
                INSERT INTO games (
                    name, store, store_id, genres, cover_image, background_image,
                    supported_platforms, release_date, playtime_hours, extra_data,
                    removed, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(store, store_id) DO UPDATE SET
                    name = excluded.name,
                    genres = COALESCE(excluded.genres, games.genres),
                    cover_image = COALESCE(excluded.cover_image, games.cover_image),
                    background_image = COALESCE(excluded.background_image, games.background_image),
                    supported_platforms = COALESCE(excluded.supported_platforms, games.supported_platforms),
                    release_date = COALESCE(excluded.release_date, games.release_date),
                    playtime_hours = COALESCE(excluded.playtime_hours, games.playtime_hours),
                    extra_data = excluded.extra_data,
                    removed = 0,
                    updated_at = excluded.updated_at
            """, (
                e["name"], store, e["store_id"],
                json.dumps(e["genres"]) if e["genres"] else None,
                cover, background,
                json.dumps(e["platforms"]) if e["platforms"] else None,
                e["release"], e["playtime"], json.dumps(extra), now,
            ))
            seen.add(e["store_id"])

        removed = 0
        if remove_missing and seen:
            # Only touch games that were previously imported from a spreadsheet
            cursor.execute(
                "SELECT id, store_id FROM games WHERE store = ? AND extra_data LIKE '%\"source\": \"spreadsheet\"%' "
                "AND (removed IS NULL OR removed = 0)",
                (store,),
            )
            stale = [row[0] for row in cursor.fetchall() if row[1] not in seen]
            for game_id in stale:
                cursor.execute("UPDATE games SET removed = 1 WHERE id = ?", (game_id,))
            removed = len(stale)

        conn.commit()
        total += len(entries)
        results.append({"name": sheet_name, "store": store, "imported": len(entries),
                        "skipped": skipped, "removed": removed})

    return {"sheets": results, "total": total}
