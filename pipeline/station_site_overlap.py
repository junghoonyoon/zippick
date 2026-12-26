"""Read the published 250 m station-platform overlap reference for a complex."""

from functools import lru_cache
import gzip
import json
from pathlib import Path

from renewal_ratio_supplement import identity_key

VERSION = "station-site-overlap-v1"
RADIUS_METERS = 250
PATH = Path(__file__).resolve().parents[1] / "data/station_site_overlap.json.gz"
EXIT_PATH = Path(__file__).resolve().parents[1] / "data/exit_site_overlap.json.gz"
SOURCE_URLS = {
    "platforms": "https://www.openstreetmap.org/copyright",
    "cadastre": "https://www.data.go.kr/data/257550/linkedData.do",
}


def key_for(entity):
    key = identity_key(entity)
    return "\x1f".join(key) if key else None


def _stamp(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except FileNotFoundError:
        return None


def revision():
    return VERSION, _stamp(PATH), _stamp(EXIT_PATH)


@lru_cache(maxsize=3)
def _load(token):
    if token is None:
        return "not_collected", {}
    try:
        with gzip.open(PATH, "rt", encoding="utf-8") as stream:
            snapshot = json.load(stream)
        if snapshot.get("version") != VERSION or not isinstance(snapshot.get("records"), dict):
            raise ValueError("invalid station overlap snapshot")
        return "ready", snapshot
    except (OSError, ValueError, TypeError, AttributeError):
        return "source_error", {}


def for_apartment(entity):
    result = {"radiusMeters": RADIUS_METERS, "affectsScore": False}
    if entity.get("aggregate") or entity.get("sectionIdentity"):
        return {**result, "status": "ambiguous_site"}
    key = key_for(entity)
    if not key:
        return {**result, "status": "identity_missing"}
    _, platform_stamp, exit_stamp = revision()
    state, snapshot = _load(platform_stamp)
    if state != "ready":
        return {**result, "status": state}
    row = snapshot["records"].get(key)
    if not row:
        return {**result, "status": "not_collected"}
    exit_result = _exit_load(exit_stamp).get(key)
    return {**result, **row, "exitReference": exit_result,
            "platformAsOf": snapshot["platformAsOf"], "sources": SOURCE_URLS}


@lru_cache(maxsize=3)
def _exit_load(token):
    if token is None:
        return {}
    try:
        with gzip.open(EXIT_PATH, "rt", encoding="utf-8") as stream:
            snapshot = json.load(stream)
        records = snapshot.get("records")
        return records if isinstance(records, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
