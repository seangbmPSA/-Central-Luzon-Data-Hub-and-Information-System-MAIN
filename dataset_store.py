"""
SQLite index + JSON snapshot cache for approved CLDHIS datasets.

Uses only Python's standard library (sqlite3, json, os, threading).
Everything lives inside ./cache/ (add cache/ to .gitignore).

  cache/datasets.db              metadata and optional display config
  cache/datasets/<id>.json       normalized JSON snapshot saved on approval
  cache/previews/<sub_id>...json temporary previews for Data Owner review
"""

import json
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime

import datasets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "cache")
DB_PATH = os.path.join(CACHE_DIR, "datasets.db")
DATASETS_DIR = os.path.join(CACHE_DIR, "datasets")
PREVIEWS_DIR = os.path.join(CACHE_DIR, "previews")

VALID_CHARTS = ("bar", "line", "stacked_bar", "pie", "doughnut", "table")
_LOCK = threading.RLock()
_INITIALIZED = False


def _ensure_dirs():
    os.makedirs(DATASETS_DIR, exist_ok=True)
    os.makedirs(PREVIEWS_DIR, exist_ok=True)


def _connect():
    _ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    global _INITIALIZED
    with _LOCK:
        if _INITIALIZED and os.path.isfile(DB_PATH):
            return
        with _connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS datasets (
                    id            TEXT PRIMARY KEY,
                    submission_id TEXT UNIQUE,
                    title         TEXT NOT NULL,
                    agency        TEXT NOT NULL,
                    format        TEXT NOT NULL,
                    file_name     TEXT NOT NULL,
                    published_as  TEXT NOT NULL,
                    unit          TEXT DEFAULT '',
                    source        TEXT DEFAULT '',
                    category      TEXT DEFAULT '',
                    default_chart TEXT DEFAULT 'bar',
                    x_key         TEXT DEFAULT '',
                    series_key    TEXT DEFAULT '',
                    row_count     INTEGER DEFAULT 0,
                    approved_by   TEXT DEFAULT '',
                    approved_on   TEXT DEFAULT '',
                    status        TEXT DEFAULT 'active',
                    cache_file    TEXT NOT NULL
                )
                """
            )
            conn.commit()
        _INITIALIZED = True


def _write_json_atomic(path, payload):
    _ensure_dirs()
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(temp, path)


def _safe_id(value):
    return bool(re.fullmatch(r"[0-9a-f]{12}", str(value or "")))


def _row_to_meta(row):
    return {
        "id": row["id"],
        "submissionId": row["submission_id"],
        "title": row["title"],
        "agency": row["agency"],
        "format": row["format"],
        "fileName": row["file_name"],
        "publishedAs": row["published_as"],
        "unit": row["unit"],
        "source": row["source"],
        "category": row["category"],
        "defaultChart": row["default_chart"],
        "xKey": row["x_key"],
        "seriesKey": row["series_key"],
        "rowCount": row["row_count"],
        "approvedBy": row["approved_by"],
        "approvedOn": row["approved_on"],
        "status": row["status"],
    }


def save_dataset(submission_item, parsed_data, reviewer_username, config=None):
    """Save a parsed snapshot and register/update it in SQLite.
    Call this AFTER the file has been uploaded to PSA Drive."""
    init_db()
    config = config or {}
    submission_id = str(submission_item["id"])
    meta = parsed_data.get("meta") or {}

    title = str(config.get("title") or parsed_data.get("title") or submission_item["file_name"]).strip()[:200]
    category = str(config.get("category") or "").strip()[:80]
    default_chart = str(config.get("defaultChart") or meta.get("defaultChart") or "bar").strip().lower()
    if default_chart not in VALID_CHARTS:
        default_chart = "bar"
    x_key = str(config.get("xKey") or "").strip()[:80]
    series_key = str(config.get("seriesKey") or "").strip()[:80]
    published_as = str(submission_item.get("published_as") or submission_item["file_name"])
    approved_on = str(submission_item.get("reviewed_on") or datetime.now().strftime("%Y-%m-%d %H:%M"))

    with _LOCK:
        with _connect() as conn:
            existing = conn.execute(
                "SELECT id FROM datasets WHERE submission_id = ?", (submission_id,)
            ).fetchone()
            dataset_id = existing["id"] if existing else secrets.token_hex(6)
            cache_file = os.path.join(DATASETS_DIR, f"{dataset_id}.json")
            _write_json_atomic(cache_file, parsed_data)

            if existing:
                conn.execute(
                    """
                    UPDATE datasets
                    SET title=?, agency=?, format=?, file_name=?, published_as=?,
                        unit=?, source=?, category=?, default_chart=?, x_key=?, series_key=?,
                        row_count=?, approved_by=?, approved_on=?, status='active', cache_file=?
                    WHERE id=?
                    """,
                    (
                        title, submission_item["agency"], parsed_data["format"],
                        submission_item["file_name"], published_as,
                        meta.get("unit", ""), meta.get("source", ""), category,
                        default_chart, x_key, series_key,
                        int(meta.get("rowCount") or len(parsed_data.get("rows") or [])),
                        reviewer_username, approved_on, cache_file, dataset_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO datasets (
                        id, submission_id, title, agency, format, file_name, published_as,
                        unit, source, category, default_chart, x_key, series_key,
                        row_count, approved_by, approved_on, status, cache_file
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    """,
                    (
                        dataset_id, submission_id, title, submission_item["agency"],
                        parsed_data["format"], submission_item["file_name"], published_as,
                        meta.get("unit", ""), meta.get("source", ""), category,
                        default_chart, x_key, series_key,
                        int(meta.get("rowCount") or len(parsed_data.get("rows") or [])),
                        reviewer_username, approved_on, cache_file,
                    ),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
            return _row_to_meta(row)


def list_datasets(agency=None, include_archived=False):
    init_db()
    clauses = []
    params = []
    if not include_archived:
        clauses.append("status = 'active'")
    if agency:
        clauses.append("LOWER(agency) = LOWER(?)")
        params.append(agency)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with _LOCK, _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM datasets {where} ORDER BY approved_on DESC, title ASC",
            params,
        ).fetchall()
    return [_row_to_meta(r) for r in rows]


def get_dataset(dataset_id, include_archived=False):
    """Return {"dataset": meta_dict, "data": parsed_json} or None if not found."""
    if not _safe_id(dataset_id):
        return None
    init_db()
    with _LOCK, _connect() as conn:
        sql = "SELECT * FROM datasets WHERE id = ?"
        if not include_archived:
            sql += " AND status = 'active'"
        row = conn.execute(sql, (dataset_id,)).fetchone()
    if row is None or not os.path.isfile(row["cache_file"]):
        return None
    with open(row["cache_file"], "r", encoding="utf-8") as f:
        parsed = json.load(f)
    meta = _row_to_meta(row)
    parsed["id"] = meta["id"]
    parsed["title"] = meta["title"]
    parsed.setdefault("meta", {})["defaultChart"] = meta["defaultChart"]
    return {"dataset": meta, "data": parsed}


def set_status(dataset_id, status):
    if status not in ("active", "archived") or not _safe_id(dataset_id):
        return None
    init_db()
    with _LOCK, _connect() as conn:
        conn.execute("UPDATE datasets SET status = ? WHERE id = ?", (status, dataset_id))
        conn.commit()
        row = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    return _row_to_meta(row) if row else None


def preview_submission(submission_id, revision, file_path, original_name, sheet=None):
    """Parse & cache a temporary preview keyed by (submission_id, revision, sheet)."""
    _ensure_dirs()
    rev_part = re.sub(r"[^0-9A-Za-z_-]", "", str(revision or "1"))
    sheet_part = re.sub(r"[^0-9A-Za-z_-]", "_", str(sheet or "default"))[:40]
    cache_path = os.path.join(PREVIEWS_DIR, f"{submission_id}-r{rev_part}-{sheet_part}.json")

    if os.path.isfile(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)

    parsed = datasets.parse_file(file_path, original_name=original_name, sheet=sheet)
    _write_json_atomic(cache_path, parsed)
    return parsed