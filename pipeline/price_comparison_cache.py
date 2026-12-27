"""Bounded, release-independent store for public price comparisons only."""
import functools
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import config
import shared_data

PATH = config.CACHE_DIR / "price_comparisons.sqlite3"
LIMIT = 1024


@functools.lru_cache(maxsize=1)
def _model():
    # Checkout paths and file timestamps change with each release.
    digest = hashlib.sha256()
    for name in ("price_comparison_cache", "report_price_comparison", "molit_transactions",
                 "apartment_identity", "apartment_sections", "apartment_transaction_addresses",
                 "apartment_search_names", "leader_trade_links", "real_estate_search",
                 "kakao_station_distances"):
        digest.update(hashlib.sha256(Path(__file__).with_name(name + ".py").read_bytes()).digest())
    return digest.hexdigest()


def _token(key):
    # key includes the data and catalog revisions, day, parcel and exact area range.
    return hashlib.sha256(json.dumps([_model(), key], default=str).encode()).hexdigest()


def read(key):
    if shared_data.mode() == "isolated" or not PATH.is_file():
        return None
    try:
        with closing(sqlite3.connect(PATH, timeout=.05)) as db:
            row = db.execute("SELECT payload FROM comparisons WHERE token=?", (_token(key),)).fetchone()
        result = json.loads(row[0]) if row else None
        if (isinstance(result, dict) and result.get("status") == "ready"
                and isinstance(result.get("peers"), list) and result["peers"]
                and all(isinstance(peer, dict) for peer in result["peers"])):
            return result
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass  # A missing or unreadable derived value is a cache miss.
    return None


def write(key, comparison):
    if shared_data.mode() == "isolated" or comparison.get("status") != "ready" or not comparison.get("peers"):
        return
    try:
        token = _token(key)
        payload = json.dumps(comparison, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(PATH, timeout=.05)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS comparisons (token TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO comparisons VALUES (?,?)", (token, payload))
            db.execute("DELETE FROM comparisons WHERE rowid <= "
                       "(SELECT rowid FROM comparisons ORDER BY rowid DESC LIMIT 1 OFFSET ?)", (LIMIT,))
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass  # Search must still work on a read-only, busy or full volume.
