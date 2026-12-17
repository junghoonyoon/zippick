"""Dated Seoul advisory inventory. The district rows are not project approvals."""
import json
import math
from functools import lru_cache
from pathlib import Path

from renewal_regulatory_assessment import fresh, number, stamp

PATH = Path(__file__).resolve().parents[1] / "data/seoul_reconstruction_advisory.json"
URL = "https://cleanup.seoul.go.kr/cleanup/view/publicIntgrPlanSttn2.do"
FIELDS = ("apartmentId", "province", "district", "legalDong", "jibun", "name", "households")


@lru_cache(maxsize=1)
def _index(version):
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        if data["url"] != URL:
            return {}
        rows = {}
        for row in data["projects"]:
            subject = row.get("identity")
            if not subject:
                continue
            key = subject["apartmentId"]
            if key in rows or row["district"] != subject["district"]:
                return {}
            rows[key] = {**row, "asOf": data["asOf"], "checkedAt": data["checkedAt"]}
        return rows
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}


def lookup(entity, day):
    if entity.get("aggregate") or entity.get("sectionIdentity") or entity.get("province") != "서울특별시":
        return None
    row = _index(stamp(PATH)).get(entity.get("apartmentId"))
    if (not row or any(not entity.get(k) or entity[k] != row["identity"].get(k) for k in FIELDS)
            or not all(fresh(row[k], day) for k in ("asOf", "checkedAt"))
            or not row.get("stage") or not row.get("project") or not number(row.get("homes"))):
        return None
    return row


def stage_record(entity, day):
    row = lookup(entity, day)
    if not row:
        return None
    return dict(id="seoul-advisory-" + str(row["row"]), name=row["project"] + " 재건축",
                address=f"{entity['legalDong']} {entity['jibun']}", projectTypeLabel="재건축",
                stageLabel="신속통합기획 " + row["stage"], sourceId="seoul-reconstruction-advisory",
                sourceUrl=URL, sourceDate=row["asOf"], checkedAt=row["checkedAt"], sourcePriority=1,
                matchMethod="reviewed_seoul_advisory", matchedSubjectApartmentId=entity["apartmentId"])


def supply(model, entity, day):
    data = model.get("redevelopmentPlanning") or {}
    plan = data.get("planning") or {}
    if (not entity.get("apartmentId") or data.get("complexId") != entity["apartmentId"]
            or plan.get("dataStatus") != "ready" or plan.get("status") == "conflict" or plan.get("conflicts")
            or entity.get("aggregate") or entity.get("sectionIdentity")):
        return None
    project = plan.get("project") or {}
    row = lookup(entity, day)
    existing = entity.get("households")
    if project:
        # A site-specific official plan takes precedence over the city snapshot.
        if project.get("scope") != "single_complex" or not number(project.get("plannedHouseholds")):
            return None
        result = dict(name=project["projectName"], plannedHouseholds=project["plannedHouseholds"],
                      basis="designation_plan", stage="구역 지정 당시 계획")
        comparable = True
    elif row:
        result = dict(name=row["project"], plannedHouseholds=row["homes"], areaSqm=row["area"],
                      basis="seoul_inventory", stage=row["stage"], sourceUrl=URL, asOf=row["asOf"])
        ref = model.get("planningReference") or {}
        land = number(ref.get("parcelAreaSqm"))
        comparable = (row.get("comparable") and number(row["area"]) and land
                      and fresh(ref.get("checkedAt"), day) and math.isclose(land, row["area"], rel_tol=.01))
    else:
        return None
    result.update(affectsOverallScore=False, financialStatus="not_assessed")
    if comparable and number(existing):
        delta = result["plannedHouseholds"] - existing
        result.update(existingHouseholds=existing, addedHouseholds=delta,
                      growthPercent=round(delta * 100 / existing, 2))
    return result
