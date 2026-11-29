# routes/spreadsheet_import.py
# Import games from an uploaded Excel workbook or CSV file

import json
import sqlite3

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ..config import DATABASE_PATH
from ..services.database_builder import create_database
from ..services.spreadsheet_import import (
    IMPORT_STORES, import_spreadsheet, preview_spreadsheet,
)

router = APIRouter(tags=["Import"])


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    return data


@router.post("/api/import/spreadsheet/preview")
async def preview_import(file: UploadFile = File(...)):
    """Read a workbook/CSV and describe each sheet so it can be mapped to a store."""
    data = await _read_upload(file)
    try:
        return {"success": True, **preview_spreadsheet(data, file.filename)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Couldn't read the file: {e}")


@router.post("/api/import/spreadsheet")
async def run_import(
    file: UploadFile = File(...),
    mapping: str = Form(...),
    skip_non_games: bool = Form(True),
    skip_not_owned: bool = Form(True),
    remove_missing: bool = Form(False),
):
    """Import the selected sheets. `mapping` is a JSON object of {sheet name: store}."""
    data = await _read_upload(file)
    try:
        sheet_map = json.loads(mapping)
        if not isinstance(sheet_map, dict) or not sheet_map:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="Pick at least one sheet to import")
    for store in sheet_map.values():
        if store not in IMPORT_STORES:
            raise HTTPException(status_code=400, detail=f"Unknown store '{store}'")

    create_database()
    conn = sqlite3.connect(DATABASE_PATH)
    try:
        result = import_spreadsheet(
            conn, data, file.filename, sheet_map,
            skip_non_games=skip_non_games,
            skip_not_owned=skip_not_owned,
            remove_missing=remove_missing,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        conn.close()

    parts = [f"{IMPORT_STORES[s['store']]}: {s['imported']}" for s in result["sheets"]]
    message = f"Imported {result['total']} games ({', '.join(parts)})"
    return {"success": True, "message": message, **result}
