"""Verified approval dates matched by name and full catalogue address."""
from functools import lru_cache
import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "data/renewal_catalogue_approval_dates.json"
FIELDS = ("name", "province", "district", "legalDong", "jibun")


def revision():
    try:
        info = PATH.stat()
        return info.st_mtime_ns, info.st_size
    except FileNotFoundError:
        return None


@lru_cache(maxsize=2)
def _records(path, token):
    if token is None:
        return {}
    return {tuple(row[k] for k in FIELDS): row for row in json.loads(path.read_text())}


def lookup(entity):
    if entity.get("aggregate") or not entity.get("jibun"):
        return None
    return _records(PATH, revision()).get(tuple(str(entity.get(k) or "") for k in FIELDS))


def with_approval(entity):
    if not entity.get("approvedAt"):
        record = lookup(entity)
        if record:
            return {**entity, "approvedAt": record["approvedAt"]}
    return entity
