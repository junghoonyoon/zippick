"""Import current ratios and their provenance from the collected site inventory."""
import argparse
from collections import Counter
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path
from urllib.parse import urlsplit


PATH = Path(__file__).resolve().parents[1] / "data/renewal_ratio_supplement.json.gz"
VERSION = "renewal-ratio-supplement-v1"
FIELDS = {"currentFar": ("floorAreaRatio", 1800), "buildingCoverage": ("buildingCoverageRatio", 100)}
ADDRESS_FIELDS = ("province", "district", "legalDong", "jibun")
SOURCE_LABELS = {
    "단지별-확보자료-종합.json": "건축물대장과 공적 면적 자료",
    "대장우선-웹보완-수집결과.json": "공개 건축물대장·단지 자료",
    "public-approved-permit-matches.json": "사용승인을 확인한 인허가 자료",
    "public-bulk-ratio-round2.json": "공개 건축물대장",
    "공공면적-용적률-건폐율-계산.json": "공개 건물 면적과 대지면적으로 계산",
    "GIS-건폐율-용적률-추정-20261121.json": "지도 속 건물과 대지 면적으로 추정",
    "title-ratio-additions.json": "건축물대장 표제부",
    "additional-register-matches.json": "건축물대장",
    "register-ratio-results.json": "건축물대장",
}


def identity_key(entity):
    address = tuple(str(entity.get(field) or "").strip() for field in ADDRESS_FIELDS)
    apt_id = str(entity.get("apartmentId") or "").strip()
    name = str(entity.get("name") or "").strip()
    if not all(address):
        return None
    if apt_id:
        return ("id", apt_id, *address)
    return ("address", name, *address) if name else None


def _url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and bool(parsed.hostname and not parsed.username and not parsed.password)
    except (ValueError, TypeError, AttributeError):
        return False


def _number(value, maximum):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 < value <= maximum


def build(inventory, as_of):
    records = {}
    counts = Counter(identity_key(row["identity"]) for row in inventory["records"].values())
    for row in inventory["records"].values():
        key = identity_key(row["identity"])
        if not key or counts[key] != 1:
            continue
        values = {}
        for source_field, (field, maximum) in FIELDS.items():
            entry = row.get("values", {}).get(source_field) or {}
            value, estimated = entry.get("value"), entry.get("estimated")
            if (not _number(value, maximum) or not isinstance(estimated, bool)
                    or entry.get("status") not in (None, "확보", "추정")):
                continue
            calculation = entry.get("calculation") or {}
            urls = list(dict.fromkeys(url for url in [*(calculation.get("sourceUrls") or []), *(entry.get("sourceUrls") or [])]
                                      if _url(url)))[:3]
            origin = entry.get("source") or ""
            method = entry.get("basis") or SOURCE_LABELS.get(origin) or entry.get("sourceLabel")
            if not method:
                method = "추가 수집 자료" if origin.endswith(".json") else origin
            if not (urls or estimated and method):
                continue
            evidence = {"value": value, "estimated": estimated, "method": method or "추가 수집 자료",
                        "sourceUrls": urls, "checkedAt": as_of, "origin": "collected"}
            span = entry.get("indicativeRange")
            if isinstance(span, list) and len(span) == 2 and all(_number(n, maximum) for n in span) and span[0] <= value <= span[1]:
                evidence["indicativeRange"] = span
            values[field] = evidence
        if values:
            records["\x1f".join(key)] = values
    return {"version": VERSION, "asOf": as_of, "records": records}


def revision():
    try:
        stat = PATH.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


@lru_cache(maxsize=2)
def _read(token):
    if token is None:
        return {}
    try:
        with gzip.open(PATH, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return {}
    return data if data.get("version") == VERSION else {}


def for_entity(entity):
    key = identity_key(entity)
    if not key or entity.get("aggregate"):
        return {}
    return _read(revision()).get("records", {}).get("\x1f".join(key), {})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("as_of")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    snapshot = build(json.loads(args.inventory.read_text(encoding="utf-8")), args.as_of)
    args.output.write_bytes(gzip.compress(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
