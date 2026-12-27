"""Read versioned planning evidence and apply it to reconstruction reports."""

import datetime as dt
from functools import lru_cache
import json
import logging
import math
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import shared_data

FILE = "redevelopment_planning.json"
VERSION = "redevelopment-planning-v1"
FLAG = "ZIPPICK_REDEVELOPMENT_PLANNING"
IDENTITY = ("apartmentId", "province", "district", "legalDong", "jibun")
FAR_KEYS = {"base": "base", "permitted": "permitted", "upper": "upper",
            "conditional_max": "conditionalMax", "approved": "approved"}
AREA_TYPES = {"district_unit_plan", "special_planning_zone", "maintenance_zone",
              "special_maintenance_zone", "station_area", "height_control", "scenic_control", "other"}
DOCUMENT_TYPES = {"district_unit_plan", "maintenance_plan", "ordinance", "special_law", "other"}
RULE_TYPES = {"zoning_upgrade", "far", "height_limit", "public_contribution", "building_coverage", "project_membership", "other"}
BOUNDARY_MAX_AGE = dt.timedelta(days=180)
LOG = logging.getLogger(__name__)


def enabled():
    return os.environ.get(FLAG, "").strip().lower() in {"1", "true", "yes"}


def date(value):
    try:
        parsed = dt.date.fromisoformat(value)
        return parsed if parsed.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def official_url(value):
    if not isinstance(value, str) or not value or any(ch.isspace() or ch == "\\" for ch in value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        return (url.scheme == "https" and url.username is None and url.password is None
                and url.port in (None, 443)
                and (host == "go.kr" or host.endswith(".go.kr") or host == "seoul.kr" or host.endswith(".seoul.kr")
                     or host in ("si.re.kr", "www.si.re.kr")))
    except ValueError:
        return False


def text(value):
    return isinstance(value, str) and bool(value.strip())


def identity(entity):
    return {field: str(entity.get(field) or "").strip() for field in IDENTITY}


def in_effect(row, day, start, end, *, require_start=False, include_expired=False):
    first, last = date(row.get(start)), date(row.get(end))
    return ((first is not None and first <= day) or (not require_start and row.get(start) is None)) and (
        (last is not None and (include_expired or day < last)) or row.get(end) is None)


def number(value, maximum=math.inf):
    return type(value) in (int, float) and 0 < value < math.inf and value <= maximum


def slot(rule):
    return (rule["ruleType"], rule.get("farKind") if rule["ruleType"] == "far" else None)


def same_scope(first, second):
    return (slot(first) == slot(second)
            and all(first.get(key) == second.get(key)
                    for key in ("planningAreaId", "appliesTo", "complexId", "scopeId")))


def verified_evidence(rule, document, day, *, include_expired=False):
    evidence = rule.get("evidence") or {}
    verified_at = date(rule.get("verifiedAt"))
    announced_at = date(document.get("announcedAt"))
    fetched_at = date(document.get("fetchedAt"))
    conditions = rule.get("conditions")
    return (
        rule.get("lifecycle") == "verified" and document.get("reviewStatus") == "verified"
        and text(rule.get("reviewer")) and verified_at and announced_at and fetched_at
        and announced_at <= fetched_at <= verified_at <= day
        and text(document.get("title")) and text(document.get("issuingAuthority"))
        and text(document.get("noticeNumber")) and official_url(document.get("sourceUrl"))
        and evidence.get("noticeNumber") == document["noticeNumber"]
        and evidence.get("sourceUrl") in (document["sourceUrl"], document.get("attachmentUrl"))
        and official_url(evidence.get("sourceUrl"))
        and ((type(evidence.get("page")) is int and evidence["page"] > 0) or text(evidence.get("section")))
        and isinstance(conditions, list)
        and all(isinstance(condition, dict) and text(condition.get("type")) and text(condition.get("description"))
                and type(condition.get("verified", False)) is bool for condition in conditions)
        and in_effect(document, day, "effectiveFrom", "effectiveTo", require_start=True, include_expired=include_expired)
        and in_effect(rule, day, "effectiveFrom", "effectiveTo", require_start=True, include_expired=include_expired)
    )


def certificate(rule, document):
    evidence = rule["evidence"]
    return {"ruleId": rule["id"], "title": document["title"], "noticeNumber": document["noticeNumber"],
            "url": evidence["sourceUrl"], "announcedAt": document["announcedAt"],
            "effectiveFrom": max(document["effectiveFrom"], rule["effectiveFrom"]),
            "verifiedAt": rule["verifiedAt"], "page": evidence.get("page"),
            "section": evidence.get("section"), "verified": True}


def current_zoning(reference, *, whole_site=False):
    zones = reference.get("zones") or []
    if not zones or not official_url(reference.get("sourceUrl")) or not date(reference.get("checkedAt")):
        return None
    return {"zoning": ", ".join(zones), "zones": list(zones), "sourceUrl": reference["sourceUrl"],
            "asOf": reference["checkedAt"], "scope": "whole_site" if whole_site else "representative_parcel",
            "parcelAreaSqm": reference.get("parcelAreaSqm"),
            "districtPlanName": reference.get("districtPlanName") or ", ".join(reference.get("districtPlans") or [])}


def validate_snapshot(snapshot):
    tables = ("planningAreas", "planningDocuments", "planningRules", "complexPlanningMatches")
    if (not isinstance(snapshot, dict) or snapshot.get("schemaVersion") != VERSION
            or not text(snapshot.get("sourceVersion")) or not date(snapshot.get("asOf"))
            or not all(isinstance(snapshot.get(table), dict) for table in tables)
            or not snapshot["planningAreas"] or not snapshot["complexPlanningMatches"]):
        raise ValueError("invalid redevelopment planning snapshot")
    areas, documents, rules, matches = (snapshot[table] for table in tables)
    for key, area in areas.items():
        if (not isinstance(area, dict) or area.get("id") != key or area.get("type") not in AREA_TYPES
                or not text(area.get("name")) or not official_url(area.get("geometrySourceUrl"))
                or not date(area.get("geometryAsOf"))):
            raise ValueError("invalid planning area")
    if any(not isinstance(row, dict) or row.get("id") != key for key, row in documents.items()):
        raise ValueError("invalid planning document")
    for key, rows in rules.items():
        if key not in areas or not isinstance(rows, list) or any(
            not isinstance(rule, dict) or not text(rule.get("id")) or rule.get("ruleType") not in RULE_TYPES
            or rule.get("planningAreaId") != key or rule.get("documentId") not in documents
            or rule.get("lifecycle") != "verified" or documents[rule["documentId"]].get("reviewStatus") != "verified"
            or (not snapshot.get("synthetic") and not re.fullmatch(
                r"[a-f0-9]{64}", documents[rule["documentId"]].get("fileHash") or "")) for rule in rows
        ):
            raise ValueError("invalid planning rules")
    for key, row in matches.items():
        if (not isinstance(row, dict) or not isinstance(row.get("identity"), dict)
                or row["identity"].get("apartmentId") != key or not all(identity(row["identity"]).values())
                or not isinstance(row.get("matches"), list)
                or (not date(row.get("boundaryAsOf")) and not (
                    row.get("boundaryAsOf") is None and row.get("status") == "needs_review"
                    and not row["matches"] and text(row.get("reviewReason"))))):
            raise ValueError("invalid planning match record")
        for match in row["matches"]:
            if (not isinstance(match, dict) or match.get("areaId") not in areas
                    or match.get("matchStatus") not in ("confirmed", "partial", "needs_review")
                    or match.get("matchMethod") not in ("polygon", "parcel_union", "point_based_estimate")
                    or (match.get("intersectionRatio") is not None and not number(match["intersectionRatio"], 1))
                    or (match["matchStatus"] == "confirmed" and match.get("intersectionRatio") != 1)):
                raise ValueError("invalid spatial match")



def _snapshot_key():
    path = shared_data.cache_path(FILE)
    if shared_data.read_only() and not path.exists():
        # A reviewed local build can be inspected before its first shared publication.
        # Once a shared snapshot exists it always takes precedence, even if invalid.
        path = shared_data.config.CACHE_DIR / "redevelopment_planning.reviewed.json"
    try:
        stat = path.stat()
        return str(path), (stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return str(path), None


def revision():
    path, token = _snapshot_key()
    return (Path(path).name, token)


@lru_cache(maxsize=2)
def _read_snapshot(path, token):
    if token is None:
        return {}
    with open(path, encoding="utf-8") as stream:
        snapshot = json.load(stream)
    validate_snapshot(snapshot)
    return snapshot


def _rule_applicability(rule, matched, area, complex_id):
    scope = rule.get("appliesTo")
    if matched.get("boundaryScope") == "representative_parcel" and not (
        scope == "parcel" and (rule["ruleType"] == "project_membership"
        or rule["ruleType"] == "far"
        and (rule.get("farKind") != "approved" or rule.get("assessmentScope") == "project_only")
        and rule.get("legalStatus") in ("current_effective", "future_conditional"))
    ):
        return False
    if scope == "building_complex":
        return rule.get("complexId") == complex_id
    if scope == "subarea":
        return bool(area.get("parentAreaId")) and rule.get("scopeId") == matched["areaId"]
    if scope == "parcel":
        return bool(matched.get("wholeSitePnu")) and rule.get("scopeId") == matched["wholeSitePnu"]
    return scope == "whole_area"


def _rule_value(rule, document, current):
    kind, far_kind = slot(rule)
    legal = rule.get("legalStatus")
    conditions = rule["conditions"]
    if legal == "future_conditional" and not conditions:
        return None
    if kind == "zoning_upgrade":
        if legal != "future_conditional" or not conditions or not current or current["scope"] != "whole_site":
            return None
        zones = ["".join(zone.split()) for zone in current["zones"]]
        target = "".join((rule.get("toZone") or "").split())
        origin = "".join((rule.get("fromZone") or "").split())
        if not origin or zones != [origin] or not target or target == origin:
            return None
        return target
    if kind == "project_membership":
        homes = rule.get("plannedHouseholds")
        if (document.get("documentType") != "maintenance_plan" or legal != "current_effective"
                or conditions or rule.get("appliesTo") not in ("parcel", "building_complex")
                or not all(text(rule.get(k)) for k in ("projectId", "projectName"))
                or rule.get("projectScope") not in ("single_complex", "integrated")
                or homes is not None and (type(homes) is not int or homes <= 0)):
            return None
        return (rule["projectId"], rule["projectName"], rule["projectScope"], homes)
    if kind == "far":
        baseline = rule.get("comparisonBaseline")
        if "assessmentScope" in rule and (
            rule["assessmentScope"] != "project_only" or far_kind != "approved"
            or not (text(rule.get("comparisonReviewReason")) or text(rule.get("comparisonNote")))
        ):
            return None
        if baseline is not None and (
            rule.get("assessmentScope") != "project_only" or not isinstance(baseline, dict)
            or not number(baseline.get("currentFar")) or not official_url(baseline.get("sourceUrl"))
            or not text(baseline.get("sourceLabel")) or not text(baseline.get("section"))
            or not re.fullmatch(r"[a-f0-9]{64}", baseline.get("fileHash") or "")
        ):
            return None
        far = rule.get("farPercent")
        if not number(far) or far_kind not in FAR_KEYS:
            return None
        if far_kind == "approved" and (
            legal != "current_effective" or document.get("documentType") != "maintenance_plan"
            or rule.get("approvalConfirmed") is not True or rule.get("appliesTo") == "whole_area"
            or any(not c.get("verified") for c in conditions)
        ):
            return None
        if far_kind == "conditional_max" and (legal != "future_conditional" or not conditions):
            return None
        return far
    if kind == "height_limit":
        value, limit = rule.get("heightLimitMeters"), math.inf
    elif kind == "public_contribution":
        value, limit = rule.get("contributionPercent"), 100
    elif kind == "building_coverage":
        value, limit = rule.get("coveragePercent"), 100
    else:
        return rule.get("description") if text(rule.get("description")) else None
    return value if number(value, limit) else None


def evaluate(entity, current, snapshot, *, day, data_status="ready"):
    """Evaluate one exact catalogue identity against a compiled, offline snapshot."""
    subject = identity(entity)
    complex_id = subject["apartmentId"]
    result = {
        "complexId": complex_id, "current": current,
        "planning": {
            "status": "current_only" if current else "unknown", "dataStatus": data_status,
            "sourceVersion": snapshot.get("sourceVersion"), "asOf": snapshot.get("asOf"),
            "synthetic": snapshot.get("synthetic") is True,
            "matchedAreas": [], "project": None, "potentialZoning": None, "far": dict.fromkeys(FAR_KEYS.values()),
            "farEvidence": {}, "conditions": [], "restrictions": [], "conflicts": [], "sources": [],
            "needsReview": True, "affectsOverallScore": False,
        },
    }
    out = result["planning"]
    if not all(subject.values()) or entity.get("aggregate") or entity.get("sectionIdentity"):
        return result
    out["parcelLookupAddress"] = " ".join(dict.fromkeys(subject[field] for field in (
        "province", "district", "legalDong", "jibun")))
    record = snapshot.get("complexPlanningMatches", {}).get(complex_id)
    as_of = date(snapshot.get("asOf"))
    if as_of is not None and (as_of > day or (data_status == "ready" and day - as_of > BOUNDARY_MAX_AGE)):
        out["dataStatus"] = "stale"
    if not record or record.get("identity") != subject or as_of is None or as_of > day:
        return result
    verified_site = record.get("currentZoning")
    verified_day = date(verified_site.get("asOf")) if verified_site else None
    zoning_conflict = False
    if (verified_day and dt.timedelta(0) <= day - verified_day <= BOUNDARY_MAX_AGE
            and out["dataStatus"] == "ready" and official_url(verified_site.get("sourceUrl"))):
        zone_set = lambda value: {"".join(zone.split()) for zone in value.get("zones", [])}
        zoning_conflict = bool(current and zone_set(current) != zone_set(verified_site))
        if not zoning_conflict:
            current = result["current"] = verified_site
            out["status"] = "current_only"
    out["boundaryAsOf"] = record.get("boundaryAsOf")
    out["spatialStatus"] = record.get("status")
    out["coverageConfirmed"] = record.get("coverageConfirmed") is True
    out["spatialReviewReason"] = record.get("reviewReason")
    if record.get("noticeReview"):
        out["noticeReview"] = record["noticeReview"]
    areas = snapshot["planningAreas"]
    documents = snapshot["planningDocuments"]
    rules = snapshot["planningRules"]
    eligible = []
    history = {}
    proposed = False
    unresolved = out["dataStatus"] != "ready"
    scoped_areas = []
    for matched in record["matches"]:
        area = areas[matched["areaId"]]
        geometry_day = date(area.get("geometryAsOf"))
        boundary_day = date(record.get("boundaryAsOf"))
        if (area["status"] == "superseded" or not geometry_day or geometry_day > day
                or not boundary_day or boundary_day > day or not in_effect(area, day, "validFrom", "validTo")):
            continue
        public_match = {**matched, **{k: area.get(k) for k in (
            "name", "type", "status", "parentAreaId", "geometryAsOf", "geometrySourceUrl")}}
        public_match.pop("wholeSitePnu", None)
        # Keep the geometry designation and the spatial result independent.
        public_match["areaStatus"] = public_match.pop("status")
        out["matchedAreas"].append(public_match)
        proposed |= area["status"] == "proposed"
        if area["status"] != "designated":
            continue
        scoped_areas.append(area)
        exact = (matched["matchStatus"] == "confirmed" and matched["matchMethod"] in ("polygon", "parcel_union")
                 and day - geometry_day <= BOUNDARY_MAX_AGE and day - boundary_day <= BOUNDARY_MAX_AGE)
        if not exact:
            unresolved = True
            continue
        for rule in rules.get(area["id"], []):
            document = documents[rule["documentId"]]
            if not _rule_applicability(rule, matched, area, complex_id):
                continue
            legal = rule.get("legalStatus")
            if legal == "proposed":
                proposed |= bool(verified_evidence(rule, document, day))
                continue
            if legal not in ("current_effective", "future_conditional"):
                continue
            if not verified_evidence(rule, document, day, include_expired=True):
                continue
            history[rule["id"]] = (rule, document)
            if not verified_evidence(rule, document, day):
                continue
            value = _rule_value(rule, document, current)
            if value is not None:
                eligible.append((rule, document, value))

    out["partialCoverage"] = any(match["matchStatus"] == "partial" for match in out["matchedAreas"])
    special = [area for area in scoped_areas if area["type"] in ("special_planning_zone", "special_maintenance_zone")]
    distinct_special = any(
        first["id"] != second["id"]
        and first.get("parentAreaId") != second["id"] and second.get("parentAreaId") != first["id"]
        for index, first in enumerate(special) for second in special[index + 1:]
    )
    out["multipleSpecialAreas"] = distinct_special
    if out["matchedAreas"]:
        out["status"] = "proposed_only" if proposed and not eligible else "overlay_detected"
    # A parent plan, partial match, or uncertain vintage cannot establish a whole-site rule.
    if zoning_conflict:
        out["status"] = "conflict"
        out["conflicts"].append({"ruleType": "current_zoning", "sources": []})
    if unresolved or distinct_special or not eligible:
        return result

    superseded = set()
    for rule, document in history.values():
        for replaced in rule.get("replacesRuleIds", []):
            prior = history.get(replaced)
            if (prior and document.get("supersedesDocumentId") == prior[0]["documentId"]
                    and document["issuingAuthority"] == prior[1]["issuingAuthority"]
                    and same_scope(rule, prior[0])
                    and document["effectiveFrom"] > prior[1]["effectiveFrom"]):
                superseded.add(replaced)

    grouped = {}
    for rule, document, value in eligible:
        if rule["id"] not in superseded:
            bucket = grouped.setdefault(slot(rule), [])
            bucket.append((rule, document, value))

    for (rule_type, far_kind), candidates in grouped.items():
        # Different conditions can mean different legal options even at the same number.
        values = {(value, rule["legalStatus"], rule.get("assessmentScope"), rule.get("comparisonReviewReason"),
                   rule.get("comparisonNote"), json.dumps(rule.get("comparisonBaseline"), sort_keys=True),
                   tuple(sorted((c["type"], c["description"], c.get("verified", False)) for c in rule["conditions"])))
                  for rule, _, value in candidates}
        if len(values) > 1:
            out["conflicts"].append({"ruleType": rule_type, "farKind": far_kind,
                                     "sources": [certificate(rule, doc) for rule, doc, _ in candidates]})
    if out["conflicts"]:
        out["status"] = "conflict"
        # The designation and its parcel membership can survive a FAR disagreement.
        membership = ("project_membership", None)
        if membership not in grouped or any(c["ruleType"] == membership[0] for c in out["conflicts"]):
            return result
        grouped = {membership: grouped[membership]}

    if not grouped:
        return result
    for (rule_type, far_kind), candidates in grouped.items():
        rule, _, value = candidates[0]
        sources = [certificate(row, source) for row, source, _ in candidates]
        out["sources"].extend(sources)
        out["conditions"].extend({**condition, "ruleId": rule["id"]} for condition in rule["conditions"])
        if rule_type == "zoning_upgrade":
            out["potentialZoning"] = {"from": rule["fromZone"], "to": rule["toZone"], "status": "conditional"}
        elif rule_type == "project_membership":
            project_id, name, scope, homes = value
            stage_history = []
            for event in rule.get("stageHistory", []):
                event_date = event.get("date")
                if isinstance(event_date, str) and re.fullmatch(r"\d{4}-\d{2}", event_date):
                    verified_date = date(event_date + "-01")
                else:
                    verified_date = date(event_date)
                if (verified_date and verified_date <= day and text(event.get("stageLabel"))
                        and official_url(event.get("sourceUrl"))):
                    stage_history.append({key: event[key] for key in ("stageLabel", "date", "sourceUrl")})
            out["project"] = {"projectId": project_id, "projectName": name, "scope": scope,
                              "plannedHouseholds": homes, "householdStatus": "designation_plan" if homes else None,
                              "stageHistory": stage_history, "sources": sources}
        elif rule_type == "far":
            key = FAR_KEYS[far_kind]
            out["far"][key] = value
            out["farEvidence"][key] = {"status": "conditional" if rule["legalStatus"] == "future_conditional"
                                       else "approved" if key == "approved" else "plan_standard",
                                       "sources": sources, "ceiling": rule.get("ceiling") is True,
                                       "scope": "representative_parcel" if rule.get("appliesTo") == "parcel"
                                       and any(m["areaId"] == rule["planningAreaId"] and m.get("boundaryScope") == "representative_parcel"
                                               for m in out["matchedAreas"]) else "whole_site"}
            if rule.get("assessmentScope") == "project_only":
                out["farEvidence"][key].update(scope="project_only",
                                               comparisonReviewReason=rule.get("comparisonReviewReason"),
                                               comparisonNote=rule.get("comparisonNote"),
                                               comparisonBaseline=rule.get("comparisonBaseline"))
        else:
            out["restrictions"].append({"type": rule_type, "value": value, "sources": sources,
                                        "status": rule["legalStatus"]})
    if out["conflicts"]:
        return result
    if out["far"]["approved"] is not None:
        out["status"] = "approved_plan_verified"
    elif out["potentialZoning"]:
        out["status"] = "conditional_upgrade_verified"
    else:
        out["status"] = "verified_plan_rules"
    out["needsReview"] = (proposed or out["far"]["approved"] is None
                          or any(not c.get("verified") for c in out["conditions"]))
    return result


def for_apartment(entity, current, *, day):
    try:
        path, token = _snapshot_key()
        snapshot = _read_snapshot(path, token)
        if snapshot.get("synthetic") and shared_data.mode() != "isolated":
            return evaluate(entity, current, {}, day=day, data_status="unavailable")
        if not snapshot:
            data_status = "not_collected"
        elif shared_data.read_only() and Path(path).name == FILE and shared_data.status()["status"] != "ready":
            data_status = "stale"
        else:
            data_status = "ready"
        return evaluate(entity, current, snapshot, day=day, data_status=data_status)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        LOG.warning("Unable to read redevelopment planning evidence", exc_info=True)
        return evaluate(entity, current, {}, day=day, data_status="unavailable")


def with_planning(model, entity, *, day=None):
    import resident_proposals
    import station_site_overlap

    day = day or dt.date.today()
    result = _with_official_planning(model, entity, day=day)
    # A cached preview may have been prepared before a plan was superseded.
    proposal = resident_proposals.for_apartment(entity, result, day)
    if proposal or "residentProposal" in result:
        result = dict(result)
        result.pop("residentProposal", None)
        if proposal:
            result["residentProposal"] = proposal
    return {**result, "stationSiteOverlap": station_site_overlap.for_apartment(entity)}


def _with_official_planning(model, entity, *, day):
    import reconstruction_statutory

    if not enabled():
        from special_renewal_scenario import is_member
        if (model.get("statutoryAssessment") and not model.get("specialRenewalScenario")
                and model["statutoryAssessment"].get("basis") != reconstruction_statutory.SPECIAL
                and not is_member(entity)):
            return model
        return reconstruction_statutory.apply(model, entity, day=day)
    from renewal_regulatory_assessment import planning_zoning_evidence

    current = planning_zoning_evidence(entity, model, day)
    data = for_apartment(entity, current, day=day)
    return reconstruction_statutory.apply(apply_to_report(model, data, entity=entity), entity, day=day)


def planning_far_assessment(plan, regulatory, profile, entity, key):
    """Compare the table's measured density against one verified planning limit."""
    if plan["dataStatus"] != "ready" or plan["status"] == "conflict":
        return None
    target = plan["far"].get(key)
    evidence = plan["farEvidence"].get(key, {})
    if not number(target) or not any(source.get("verified") is True for source in evidence.get("sources", [])):
        return None

    assessment = {"basis": key, "targetFar": target, "scope": evidence.get("scope"),
                  "stars": None, "affectsOverallScore": False}
    if evidence.get("scope") == "project_only":
        baseline = evidence.get("comparisonBaseline")
        if baseline:
            result = _assess_far_reference(assessment, {"observed": {"floorAreaRatio": baseline["currentFar"]}},
                                           {}, entity, "district_plan_reference")
            return {**result, "currentFarSource": baseline, "comparisonNote": evidence.get("comparisonNote")}
        if evidence.get("comparisonReviewReason"):
            return {**assessment, "reviewStatus": "needsReview",
                    "comparisonReviewReason": evidence["comparisonReviewReason"]}
    return _assess_far_reference(assessment, regulatory, profile, entity, "district_plan_reference")


def zoning_reference_assessment(data, regulatory, profile, entity, *, rated):
    """Compare residential limits separately from an approved project FAR."""
    from renewal_zoning_policy import NATIONAL_RANGES, NATIONAL_SOURCE

    plan = data["planning"]
    current = data.get("current") or {}
    parcel = regulatory.get("parcel") or {}
    zones = ["".join(zone.split()) for zone in current.get("zones") or []]
    parcel_zones = ["".join(zone.split()) for zone in parcel.get("zones") or []]
    if (plan["dataStatus"] != "ready" or plan["status"] == "conflict" or plan["conflicts"]
            or regulatory.get("sourceState") or len(zones) != 1 or parcel_zones != zones):
        return None

    zone = zones[0]
    if not zone.endswith("주거지역") or zone not in NATIONAL_RANGES:
        return None
    row = next((value for value in regulatory.get("ordinanceReferences", [])
                if "".join((value.get("zoneName") or "").split()) == zone), {})
    ordinance_far = row.get("apartmentFar") or row.get("generalFar")
    clause = row.get("apartmentFarClause") or row.get("farClause")
    source_url = row.get("sourceUrl")
    ordinance = None
    if number(ordinance_far) and official_url(source_url) and clause:
        ordinance = {"far": ordinance_far, "sourceUrl": source_url,
                     "sourceLabel": clause, "checkedAt": row.get("checkedAt")}
    basis = "national_residential_maximum"
    reference = {"sourceUrl": NATIONAL_SOURCE["url"], "sourceLabel": NATIONAL_SOURCE["label"],
                 "basis": basis, "targetFar": NATIONAL_RANGES[zone][1], "scope": current["scope"],
                 "stars": None, "affectsOverallScore": False, "approvedCapacity": False,
                 "zone": zone, "ordinance": ordinance}
    if zone in ("제1종전용주거지역", "제1종일반주거지역"):
        reference["useRestriction"] = f"{zone}은 일반 규정상 아파트 신축이 제한돼 별도 요건을 확인해야 해요."
    return _assess_far_reference(reference, regulatory, profile, entity, basis) if rated else reference


def _assess_far_reference(assessment, regulatory, profile, entity, score_basis):
    from renewal_regulatory_assessment import density_peer_comparison, site_assessment

    target = assessment["targetFar"]
    observed = regulatory.get("observed") or {}
    estimates = regulatory.get("ratioEvidence") or {}
    current = observed.get("floorAreaRatio")
    if estimates.get("floorAreaRatio", {}).get("estimated"):
        return {**assessment, "scoreReviewReason": "current_far_estimated"}
    if regulatory.get("sourceState") or not number(current):
        return {**assessment, "scoreReviewReason": "current_far_unverified"}
    scope_differs = profile.get("householdScopeDiffers")
    if scope_differs:
        land = profile.get("landAreaSqm")
        floor = profile.get("floorAreaForRatioSqm")
        if not (score_basis == "national_residential_maximum"
                and profile.get("scope") == "whole_registered_site"
                and number(land) and number(floor)
                and math.isclose(current, 100 * floor / land, abs_tol=0.1)):
            return {**assessment, "scoreReviewReason": "current_far_scope_differs"}

    measured = {"floorAreaRatio": current}
    coverage = observed.get("buildingCoverageRatio")
    if not scope_differs and number(coverage, 100) and not estimates.get("buildingCoverageRatio", {}).get("estimated"):
        measured["buildingCoverageRatio"] = coverage
    comparison = density_peer_comparison(entity, profile) if "buildingCoverageRatio" in measured else {}
    site = site_assessment(measured, {}, {}, {"ordinaryFar": target, "scoreBasis": score_basis},
                           False, comparison=comparison, require_cap=True)
    return {**assessment, "currentFar": current, "differencePp": round(target - current, 2),
            "stars": site["stars"], "scoreReason": site["scoreReason"], "coverageImpact": site["coverageImpact"],
            "coverageVote": next((row["vote"] for row in site["indicators"]
                                  if row["key"] == "buildingCoverageRatio"), None),
            "peerSummary": comparison.get("summary") if site["coverageImpact"] else None}


def apply_to_report(model, data, *, entity=None):
    """Publish one project-scoped decision to the full report, refresh and candidate APIs."""
    plan = data["planning"]
    project = plan["project"]
    integrated = bool(project and project["scope"] == "integrated")
    approved = plan["far"]["approved"]
    review = model.get("aiReview") or {}
    regulatory = review.get("regulatoryComparison") or {}
    capacity = regulatory.get("capacityReview") or {}
    if plan["dataStatus"] != "ready":
        reason = plan["dataStatus"]
    elif plan["status"] == "conflict":
        reason = "conflicting_evidence"
    elif not plan["matchedAreas"]:
        reason = plan.get("spatialReviewReason") or "no_verified_area_match"
    elif not plan["sources"]:
        reason = (plan.get("noticeReview") or {}).get("reason") or "no_applicable_verified_rule"
    else:
        reason = None if approved is not None else "approved_project_far_unconfirmed"
    plan["decisionTrace"] = {
        "matchedAreaIds": [m["areaId"] for m in plan["matchedAreas"]],
        "appliedRuleIds": [s["ruleId"] for s in plan["sources"]],
        "legacyBasisKind": capacity.get("basisKind"), "fallbackUsed": False, "reviewReason": reason,
    }
    scenarios = []
    if (not integrated and not plan["sources"] and not plan["conflicts"]
            and capacity.get("basisKind") in ("apartment_ordinance", "commercial_zoning_reference")
            and number(capacity.get("targetFar"))):
        scenarios.append({"basisKind": capacity["basisKind"], "assumedFar": capacity["targetFar"],
                          "sources": capacity.get("sources", []), "affectsOverallScore": False})
    plan["scenarios"] = scenarios
    profile = model.get("profile") or {}
    subject = entity or model.get("identity") or {}
    conditional = planning_far_assessment(plan, regulatory, profile, subject, "conditionalMax")
    upper = planning_far_assessment(plan, regulatory, profile, subject, "upper")
    approved_assessment = planning_far_assessment(plan, regulatory, profile, subject, "approved")
    ordinary_confirmed = (plan.get("spatialStatus") == "no_match" and plan.get("coverageConfirmed")
                          and not (regulatory.get("parcel") or {}).get("districtPlanName")
                          and (model.get("projectPlan") or {}).get("status") == "not_found")
    reference = (None if conditional or upper or approved_assessment else
                 zoning_reference_assessment(data, regulatory, profile, subject, rated=ordinary_confirmed))
    plan["farAssessment"] = approved_assessment or conditional or upper or (reference if ordinary_confirmed else None)
    plan["farReviewStatus"] = "ready" if plan["farAssessment"] else "needsReview"
    plan["decisionTrace"]["assessmentBasis"] = (plan["farAssessment"] or {}).get("basis")
    if (plan["farAssessment"] or {}).get("reviewStatus") == "needsReview":
        plan["decisionTrace"]["reviewReason"] = "project_scope_not_comparable"
    if score_reason := (plan["farAssessment"] or {}).get("scoreReviewReason"):
        plan["decisionTrace"]["scoreReviewReason"] = score_reason
    plan["zoningReferenceAssessment"] = reference
    if reference and reference["ordinance"]:
        plan["scenarios"] = [scenario for scenario in scenarios
                             if scenario["assumedFar"] != reference["ordinance"]["far"]]
    plan["decisionTrace"]["zoningReferenceBasis"] = reference["basis"] if reference else None
    headline = ("통합 정비사업의 고시 내용을 확인했어요." if integrated else
                "정비사업의 확정 용적률을 확인했어요." if approved is not None else
                "정비사업의 확정 용적률을 확인할 자료가 필요해요.")
    # Keep independently sourced building and remodeling evidence. Rebuild all
    # reconstruction conclusions from this decision so cached legacy ratings cannot escape.
    result = {**model, "redevelopmentPlanning": data, "basis": None, "grade": "not_assessed",
              "heading": headline, "summary": "", "feasibility": {
                  "version": "reconstruction-feasibility-v2", "status": "needsReview", "rating": None,
                  "financialStatus": "not_assessed", "headline": headline, "affectsOverallScore": False}}
    if project:
        source = project["sources"][0]
        result["projectPlan"] = {**project, "status": "ready", "identityMatch": "verified_planning_rule",
                                 "apartmentId": data["complexId"], "sourceUrl": source["url"],
                                 "sourceLabel": source["noticeNumber"], "sourceDate": source["announcedAt"]}
    supply = dict(result.pop("reconstructionSupply", None) or {})
    if not integrated and official_url(supply.get("sourceUrl")) and not supply.get("stale"):
        # Retain published household facts, never the former estimated allocation or FAR.
        if supply.get("allocationEstimated"):
            for field in ("memberHouseholds", "generalSaleHouseholds", "publicHousingHouseholds", "allocationEstimated"):
                supply.pop(field, None)
        for field in ("plannedFloorAreaRatio", "zoningPlanFloorAreaRatioLimit"):
            supply.pop(field, None)
        result["reconstructionSupply"] = supply
    if review:
        comparison = {key: regulatory[key] for key in (
            "version", "identity", "catalogueSubject", "checkedAt", "sourceState", "observed", "parcel",
            "ratioEvidence", "remodelingAssessment", "officialProjects", "sources") if key in regulatory}
        comparison.update(status="needsReview" if approved is None else "approved_plan_verified",
                          headline=headline, siteAssessment=None, points=None, affectsOverallScore=False,
                          capacityReview={"basisKind": "approved_plan", "targetFar": approved,
                                          "sources": plan["farEvidence"]["approved"]["sources"]} if approved is not None else None,
                          criteria=[r for r in regulatory.get("criteria", []) if r.get("key", "").startswith("remodeling")],
                          methods=[r for r in regulatory.get("methods", []) if r.get("method") == "remodeling"])
        retained = {k: review[k] for k in ("version", "method", "status", "remodelingAge", "remodelingConditions",
                                           "sourceIssue", "paidCalls") if k in review}
        result["aiReview"] = {**retained, "headline": headline, "affectsScore": False, "rows": [], "opinions": [],
                              "rating": {"state": "missing", "stars": None, "points": None, "affectsOverallScore": False},
                              "comparison": {"preferredMethod": None, "selectedPoints": None, "headline": headline},
                              "regulatoryComparison": comparison}
    return result
