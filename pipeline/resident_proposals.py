"""Dated resident proposals. Never a planning rule, approval, rating or financial input."""
import datetime as dt
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import apartment_identity
import config
import persistent_json_store as store
import shared_data

FILE = "resident_proposals.json"
RUN = "resident_proposals_run.json"
REVIEWS = config.ROOT / "data/resident_proposal_reviews.json"
FIELDS = ("apartmentId", "province", "district", "legalDong", "jibun")
MAX_DAYS = 365


def valid_url(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and not parts.username and not parts.password
                and parts.port in (None, 443) and not re.search(r"[\s\\]", url)
                and bool(re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", parts.hostname or "")))
    except (ValueError, TypeError, AttributeError):
        return False


def validate(data):
    if data["version"] != 1 or not isinstance(data["records"], list):
        raise ValueError("invalid resident proposal snapshot")
    for row in data["records"]:
        identity = row["identity"]
        far, homes = row.get("targetFar"), row.get("targetHouseholds")
        scope, current_homes = row.get("scope"), row.get("currentHouseholds")
        no_figures = far is None and homes is None
        if (any(not isinstance(identity[f], str) or not identity[f].strip() for f in FIELDS)
                or not identity["apartmentId"].isdecimal() or not valid_url(row["url"])
                or dt.date.fromisoformat(row["date"]).isoformat() != row["date"]
                or type(row.get("station", False)) is not bool
                or (far is not None and (type(far) not in (int, float) or not 0 < far <= 1500))
                or (homes is not None and (type(homes) is not int or not 0 < homes <= 100000))
                or (scope is not None and scope != "combined_complex")
                or (scope == "combined_complex" and
                    (type(current_homes) is not int or not 0 < current_homes <= 100000 or homes is None))
                or (scope is None and current_homes is not None)
                or type(row.get("superseded", False)) is not bool
                or row.get("disclosedOnly", False) is not (no_figures and not row.get("superseded"))
                or (row.get("superseded") and not no_figures)):
            raise ValueError("invalid resident proposal")
        if (row.get("reviewStatus") not in (None, "held", "excluded")
                or (row.get("reviewReason") is not None
                    and (not isinstance(row["reviewReason"], str) or not row["reviewReason"].strip()))):
            raise ValueError("invalid resident proposal review")


def validate_snapshot(data):
    if data["status"] not in ("ready", "stale"):
        raise ValueError("invalid resident proposal state")
    validate(data)


def _stamp(path):
    try:
        info = path.stat()
        return str(path), info.st_mtime_ns, info.st_size
    except FileNotFoundError:
        return str(path), 0, 0


def revision():
    return _stamp(REVIEWS), _stamp(shared_data.cache_path(FILE))


@lru_cache(maxsize=3)
def _index(stamps):
    records = {}
    state = "not_collected"
    for i, (path, modified, _) in enumerate(stamps):
        if not modified:
            continue
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if i:
                validate_snapshot(data)
                state = data["status"]
            else:
                validate(data)
            for row in data["records"]:
                key = row["identity"]["apartmentId"]
                records.setdefault(key, []).append(dict(row, reviewed=not i))
        except (ValueError, OSError, TypeError, AttributeError, KeyError):
            logging.exception("Resident proposal snapshot rejected")
            state = "error"
    return state, records


def status():
    state, records = _index(revision())
    result = dict(status=state, mode=shared_data.mode(),
                  complexes=sum(any(not r.get("superseded") for r in rows) for rows in records.values()))
    if shared_data.mode() == "primary":
        from resident_proposal_survey import status as survey_status

        result["survey"] = survey_status()
        deep_survey = store.read_json_object(shared_data.cache_path("resident_proposal_deep_survey.json"))
        result["deepSurvey"] = (deep_survey.get("summary") or
                                {"status": (deep_survey.get("latest") or {}).get("status", "not_started"),
                                 "total": 0, "completed": 0, "unprocessed": 0})
        run = store.read_json_object(shared_data.cache_path(RUN))
        result["lastRun"] = run
        if run.get("failed") or run.get("snapshotError"):
            result["status"] = "stale" if records else "error"
    return result


def for_apartment(entity, model, day):
    key = str(entity.get("apartmentId") or "")
    if (not key or entity.get("aggregate") or entity.get("sectionIdentity")
            or str(model.get("apartmentId")) != key):
        return None
    state, index = _index(revision())
    if key not in index:
        return None
    subject = {f: str(entity.get(f) or "") for f in FIELDS}
    subject["jibun"] = apartment_identity.entity_parcel(entity)
    identity = model.get("identity") or {}
    if any(identity.get(f) and str(identity[f]) != subject[f] for f in FIELDS):
        return None
    # Only look up official milestones for complexes with an actual proposal.
    import reconstruction_ai
    own = reconstruction_ai._development(entity, day)
    zone = own.get("specialZone") or {}
    planning = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
    project = model.get("projectPlan") or {}
    # A provincial dataset can include a 예정구역 row before actual designation.
    stages = [project, *(own.get("projects") or [])]
    if (own.get("status") in ("completed_or_cancelled", "not_applicable", "identity_unresolved")
            or (own.get("planningZones") or {}).get("project") or zone.get("designation")
            or (zone.get("latestNotice") or {}).get("kind") in ("withdrawal", "designation")
            or planning.get("project") or (planning.get("far") or {}).get("approved") is not None
            or planning.get("status") == "approved_plan_verified" or model.get("reconstructionSupply")
            or project.get("status") in ("completed_or_cancelled", "completed", "cancelled")
            or (project.get("status") == "ready" and not project.get("stageLabel"))
            or any(re.search(r"구역지정(?!신청|제안|예정|준비|전)|사업시행|관리처분|착공|준공|조합설립인가|리모델링|구역해제",
                             re.sub(r"\s+", "", str(p.get("stageLabel", "")) + str(p.get("projectTypeLabel") or p.get("projectType", ""))))
                   for p in stages)):
        return None
    rows = [r for r in index[key] if r["identity"] == subject
            and 0 <= (day - dt.date.fromisoformat(r["date"])).days <= MAX_DAYS]
    if not rows:
        return None
    latest = max(r["date"] for r in rows)
    rows = [r for r in rows if r["date"] == latest]
    if any(r.get("reviewStatus") == "excluded" for r in rows):
        return None
    if any(r.get("reviewStatus") == "held" for r in rows):
        return dict(status="conflict", identity=subject, date=latest)
    if any(r.get("superseded") for r in rows):
        return None
    if any(len({r[f] for r in rows if f in r}) > 1 for f in ("targetFar", "targetHouseholds")):
        return dict(status="conflict", identity=subject, date=latest)
    # Keep a single document intact. Never splice figures from different news items.
    row = max(rows, key=lambda r: (r["reviewed"], bool(r.get("targetFar")), bool(r.get("targetHouseholds"))))
    stale = (state in ("stale", "error") or own.get("status") in ("error", "connection_error")
             or shared_data.status()["status"] in ("stale", "unavailable"))
    return dict(row, status="stale" if stale else "reported", affectsScore=False)
