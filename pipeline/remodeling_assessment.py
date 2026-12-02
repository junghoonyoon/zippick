"""Preliminary remodeling assessment from identity-matched current buildings."""

import calendar
import datetime as dt
from functools import lru_cache
import gzip
import json
import math

import config

VERSION = "remodeling-site-v1"
PATH = config.ROOT / "data" / "remodeling_site_evidence.json.gz"
ADDRESS_FIELDS = ("province", "district", "legalDong", "jibun")
LAW_URL = "https://law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1030956351"
FLOOR_RULE_URL = "https://www.law.go.kr/LSW/lsSideInfoP.do?docCls=jo&joBrNo=00&joNo=0013&lsiSeq=289499&urlMode=lsScJoRltInfoR"
VERIFIED_15_YEAR_REGIONS = {"서울특별시", "인천광역시", "경기도"}


def identity_key(entity):
    address = tuple(str(entity.get(field) or "").strip() for field in ADDRESS_FIELDS)
    apt_id = str(entity.get("apartmentId") or "").strip()
    name = str(entity.get("name") or "").strip()
    if entity.get("aggregate") or not all(address[:3]):
        return None
    if apt_id:
        return "\x1f".join(("id", apt_id, *address))
    if name and address[-1]:
        return "\x1f".join(("address", name, *address))
    return None


def revision():
    try:
        stamp = PATH.stat()
        return VERSION, stamp.st_mtime_ns, stamp.st_size, "potential-v1"
    except OSError:
        return VERSION, None, None


@lru_cache(maxsize=1)
def _read(token):
    if token[1] is None:
        return {}
    try:
        with gzip.open(PATH, "rt", encoding="utf-8") as stream:
            snapshot = json.load(stream)
    except (OSError, ValueError):
        return {}
    if not isinstance(snapshot, dict) or snapshot.get("version") != VERSION:
        return {}
    return snapshot.get("records") or {}


def _approval_bounds(value):
    value = str(value or "").strip()
    if len(value) == 8 and value.isdecimal():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    try:
        if len(value) == 4 and value.isdecimal():
            year = int(value)
            return dt.date(year, 1, 1), dt.date(year, 12, 31)
        if len(value) == 7:
            first = dt.date.fromisoformat(f"{value}-01")
            return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])
        date = dt.date.fromisoformat(value)
        return date, date
    except ValueError:
        return None


def coverage_value(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 < value <= 100)


GRADES = (None, "매우 나쁨", "나쁨", "보통", "좋음", "매우 좋음")


def valid_floors(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0 and int(value) == value)


def vertical_score(efficiency):
    return 1 + sum(efficiency >= boundary for boundary in (5, 10, 15, 20))


def potential(floors, coverage, buildings=None, *, legal_current=True):
    floor = int(floors) if valid_floors(floors) else None
    limit = (3 if floor >= 15 else 2) if floor and legal_current else None
    efficiency = 100 * limit / floor if limit else None
    rows = []
    if (limit and buildings and all(valid_floors(row.get("floors")) for row in buildings)
            and max(row["floors"] for row in buildings) == floor):
        for building in buildings:
            count = int(building["floors"])
            added = 3 if count >= 15 else 2
            rate = 100 * added / count
            rows.append({"name": building["name"], "floors": count, "addedFloors": added,
                         "efficiency": rate, "score": vertical_score(rate)})
        # Equal floor plates when floor areas for the individual stories are unknown.
        efficiency = 100 * sum(row["addedFloors"] for row in rows) / sum(row["floors"] for row in rows)
    vertical = vertical_score(efficiency) if efficiency is not None else None
    horizontal = 1 + sum(coverage < boundary for boundary in (15, 20, 25, 30)) if coverage_value(coverage) else None
    stars = max(vertical, horizontal) if vertical and horizontal else None
    grade_text = ("매우 낮아요", "낮아요", "보통이에요", "높아요", "매우 높아요")
    title = f"리모델링 잠재력은 {grade_text[stars - 1]}." if stars else "리모델링 잠재력은 일부 자료가 더 필요해요."
    missing = []
    if not floor:
        missing.append("주거동 층수")
    elif not legal_current:
        missing.append("수직증축 법령 기준")
    if not horizontal:
        missing.append("단지 전체 건폐율")
    reason = ("종합 점수를 매기려면 " + " 및 ".join(missing) + " 확인이 필요해요." if missing else
              "수직증축과 수평증축 중 점수가 높은 쪽을 대표 점수로 써요.")
    return {"scoreVersion": "potential-v1", "stars": stars, "grade": GRADES[stars] if stars else None,
            "title": title, "reason": reason, "verticalScore": vertical, "horizontalScore": horizontal,
            "verticalGrade": GRADES[vertical] if vertical else None, "horizontalGrade": GRADES[horizontal] if horizontal else None,
            "maxAddedFloors": limit, "verticalEfficiency": efficiency, "buildingEvaluations": rows}


def evaluate(entity, profile, *, day=None):
    key = identity_key(entity)
    if not key:
        return None
    evidence = _read(revision()).get(key, {})
    if not entity.get("apartmentId") and not evidence:
        return None
    registered = profile if profile.get("scope") == "whole_registered_site" else {}
    coverage = evidence.get("coverage")
    official = registered.get("buildingCoverageRatio")
    if coverage_value(official):
        coverage = {"value": official, "estimated": False, "method": "건축물대장",
                    "sourceUrls": [registered["sourceUrl"]] if registered.get("sourceUrl") else [],
                    "checkedAt": registered.get("fetchedAt")}
    floor = evidence.get("floor")
    day = day or dt.date.today()
    bounds = _approval_bounds(evidence.get("approvedAt") or entity.get("approvedAt") or registered.get("approvedAt"))
    if registered.get("floorScope") == "all_residential_buildings" and valid_floors(registered.get("maxFloors")):
        floor = {"value": int(registered["maxFloors"]), "method": "건축물대장 주거동 대조",
                 "sourceUrl": registered.get("floorSourceUrl") or registered.get("sourceUrl")}
    assessment = potential((floor or {}).get("value"), (coverage or {}).get("value"),
                           registered.get("residentialBuildingFloors"))
    threshold = 15 if entity.get("province") in VERIFIED_15_YEAR_REGIONS else 20
    age_status = "unknown"
    if bounds and bounds[0] <= day:
        ages = [day.year - date.year - ((day.month, day.day) < (date.month, date.day)) for date in bounds[::-1]]
        age_status = "met" if ages[0] >= threshold else "not_yet" if ages[1] < 15 else "unknown"
    result = {**assessment, "version": VERSION, "status": "rated" if assessment["stars"] else "missing",
              "ageStatus": age_status, "highestResidentialFloors": floor, "buildingCoverage": coverage,
              "legalSourceUrl": FLOOR_RULE_URL, "ageSourceUrl": LAW_URL}
    if not entity.get("apartmentId"):
        result["addressIdentity"] = {field: entity[field] for field in ("name", *ADDRESS_FIELDS)}
    return result
