"""Offline import and review of planning geometry and official notice evidence."""

import argparse
from collections import defaultdict
from functools import lru_cache
import datetime as dt
import hashlib
import json
import math
from pathlib import Path

import persistent_json_store as store
import redevelopment_planning as planning
import shared_data

PROJECTED_CRS = "EPSG:5179"
WGS84 = "EPSG:4326"
AREA_TOLERANCE = 0.01  # Square metres; filters floating-point boundary contacts.
PARCEL_SEAM_TOLERANCE = 1  # Only with independent, exact parcel evidence.
MAX_DOCUMENTED_PARCEL_SEAM = 2  # Square metres with a separately recorded boundary discrepancy.
RULE_LIFECYCLES = {"draft", "reviewed", "verified", "rejected", "superseded"}
DOCUMENT_STATES = {"raw", "extracted", "needs_review", "verified", "rejected"}
AREA_STATES = {"designated", "proposed", "superseded", "unknown"}
LEGAL_STATES = {"current_effective", "future_conditional", "proposed", "unknown"}
SCOPES = {"whole_area", "subarea", "parcel", "building_complex", "unknown"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def index(rows, label):
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be a list")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not planning.text(row.get("id")) or row["id"] in indexed:
            raise ValueError(f"missing or duplicate ID in {label}")
        indexed[row["id"]] = row
    return indexed


def check_dates(row, *names):
    for name in names:
        if row.get(name) is not None and planning.date(row[name]) is None:
            raise ValueError(f"{row['id']}: invalid {name}")
    starts, ends = map(lambda key: planning.date(row.get(key)), names[:2])
    if starts and ends and starts >= ends:
        raise ValueError(f"{row['id']}: end date must follow start date")


@lru_cache(maxsize=16)
def projector(source, target):
    from pyproj import Transformer

    return Transformer.from_crs(source, target, always_xy=True).transform


def geometry(value, crs, *, point=False, target=PROJECTED_CRS):
    from shapely import transform
    from shapely.geometry import shape

    if not isinstance(crs, str) or not crs:
        raise ValueError("geometry CRS is required")
    geom = shape(value)
    expected = ("Point",) if point else ("Polygon", "MultiPolygon")
    if (geom.geom_type not in expected or geom.is_empty or not geom.is_valid
            or not all(math.isfinite(v) for v in geom.bounds)):
        raise ValueError("invalid geometry")
    lon_lat = transform(geom, projector(crs, WGS84), interleaved=False)
    x1, y1, x2, y2 = lon_lat.bounds
    if not (124 <= x1 <= x2 <= 132 and 32 <= y1 <= y2 <= 40):
        raise ValueError("geometry falls outside Korea; check CRS")
    output = transform(geom, projector(crs, target), interleaved=False)
    if (not output.is_valid or output.is_empty or not all(math.isfinite(v) for v in output.bounds)
            or (not point and output.area <= (AREA_TOLERANCE if target == PROJECTED_CRS else 0))):
        raise ValueError("invalid projected geometry")
    return output


def single_parcel_zoning(row, parcel, pnu, site, as_of):
    evidence = row.get("currentZoning")
    if evidence is None:
        return None
    source_date = planning.date(evidence.get("asOf"))
    if (not pnu or evidence.get("pnu") != pnu or not source_date or source_date > as_of
            or not planning.text(evidence.get("zone")) or not planning.text(evidence.get("sourceFeatureId"))
            or not planning.official_url(evidence.get("sourceUrl"))
            or not planning.official_url(evidence.get("confirmationUrl"))
            or not planning.text(evidence.get("confirmationSection"))):
        raise ValueError(f"{row['id']}: invalid current zoning evidence")
    zone = geometry(evidence["geometry"], evidence.get("crs"))
    remainder = site.difference(zone).area
    if remainder > PARCEL_SEAM_TOLERANCE or remainder / site.area > 0.0001:
        raise ValueError(f"{row['id']}: current zoning does not cover the documented parcel")
    return {"zoning": evidence["zone"], "zones": [evidence["zone"]], "scope": "whole_site",
            "sourceUrl": evidence["sourceUrl"], "asOf": evidence["asOf"], "pnu": parcel["pnu"],
            "sourceFeatureId": evidence["sourceFeatureId"], "coverageRatio": 1 - remainder / site.area,
            "confirmationUrl": evidence["confirmationUrl"], "confirmationSection": evidence["confirmationSection"]}


def match_areas(areas, shapes, complexes, *, as_of):
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    tree = STRtree(shapes)
    results = {}
    for complex_id, row in complexes.items():
        subject = planning.identity(row)
        if not all(subject.values()) or subject["apartmentId"] != complex_id:
            raise ValueError(f"{complex_id}: full catalogue identity is required")
        boundary_date = planning.date(row.get("boundaryAsOf"))
        method = row.get("matchMethod")
        if not planning.official_url(row.get("boundarySourceUrl")) or not boundary_date or boundary_date > as_of:
            raise ValueError(f"{complex_id}: invalid boundary provenance")
        if method == "parcel_union":
            parcels = row.get("parcels")
            if not isinstance(parcels, list) or not parcels:
                raise ValueError(f"{complex_id}: parcel geometries are required")
            geom = unary_union([geometry(parcel["geometry"], parcel.get("crs") or row.get("crs")) for parcel in parcels])
        elif method in ("polygon", "point_based_estimate"):
            geom = geometry(row.get("geometry"), row.get("crs"), point=method == "point_based_estimate")
        else:
            raise ValueError(f"{complex_id}: invalid match method")
        exact_boundary = row.get("completeBoundaryVerified") is True and method != "point_based_estimate"
        single_pnu = None
        representative = (method == "parcel_union" and not exact_boundary
                          and row.get("representativeParcelVerified") is True and len(parcels) == 1)
        if method == "parcel_union" and (exact_boundary or representative) and len(parcels) == 1:
            candidate = parcels[0].get("pnu")
            if isinstance(candidate, str) and len(candidate) == 19 and candidate.isascii() and candidate.isdigit():
                single_pnu = candidate
        zoning = single_parcel_zoning(row, parcels[0] if single_pnu else {}, single_pnu, geom, as_of)
        if representative and zoning:
            zoning["scope"] = "representative_parcel"
        matches = []
        for idx in sorted(tree.query(geom, predicate="intersects")):
            area, polygon = areas[idx], shapes[idx]
            if method == "point_based_estimate":
                if not polygon.contains(geom):
                    continue
                ratio, status = None, "needs_review"
            else:
                size = polygon.intersection(geom).area
                if size <= AREA_TOLERANCE:
                    continue
                ratio = min(1, size / geom.area)
                remainder = geom.area - size
                proof = area.get("documentedWholeParcels", {}).get(single_pnu)
                seam = (proof or {}).get("boundarySeamToleranceSqm", PARCEL_SEAM_TOLERANCE)
                recorded_parcel = proof is not None and remainder <= seam and ratio >= 0.9999
                if recorded_parcel:
                    # The decision record explicitly covers this complete cadastral parcel.
                    measured_ratio = ratio
                status = ("partial" if remainder > AREA_TOLERANCE and not recorded_parcel
                          else "confirmed" if exact_boundary or (representative and recorded_parcel) else "needs_review")
                if status == "confirmed":
                    ratio = 1.0
            matches.append({"areaId": area["id"], "intersectionRatio": ratio,
                            "matchMethod": method, "matchStatus": status, "wholeSitePnu": single_pnu,
                            "boundarySourceUrl": row["boundarySourceUrl"],
                            "boundaryScope": "representative_parcel" if method == "parcel_union" and not exact_boundary else "whole_site"})
            if method != "point_based_estimate" and recorded_parcel:
                matches[-1].update(measuredIntersectionRatio=measured_ratio,
                                   parcelScopeBasis=area["documentedWholeParcels"][single_pnu])
        statuses = {match["matchStatus"] for match in matches}
        status = ("partial" if "partial" in statuses else "needs_review" if "needs_review" in statuses
                  else "confirmed" if matches else "no_match" if exact_boundary else "needs_review")
        results[complex_id] = {"identity": subject, "matches": matches, "status": status,
                               "boundaryAsOf": row["boundaryAsOf"], "boundarySourceUrl": row["boundarySourceUrl"]}
        if row.get("coverageConfirmed") is True and exact_boundary:
            results[complex_id]["coverageConfirmed"] = True
        if row.get("reviewReason"):
            results[complex_id]["reviewReason"] = row["reviewReason"]
        if zoning:
            results[complex_id]["currentZoning"] = zoning
    return results


def validate_registry(registry):
    documents = index(registry.get("documents", []), "documents")
    rules = index(registry.get("rules", []), "rules")
    for key, doc in documents.items():
        check_dates(doc, "effectiveFrom", "effectiveTo", "announcedAt", "fetchedAt", "sourceUpdatedAt")
        prior = doc.get("supersedesDocumentId")
        if (doc.get("documentType") not in planning.DOCUMENT_TYPES or doc.get("reviewStatus") not in DOCUMENT_STATES
                or not planning.official_url(doc.get("sourceUrl"))
                or (doc.get("attachmentUrl") is not None and not planning.official_url(doc["attachmentUrl"]))
                or (prior is not None and (prior == key or prior not in documents))):
            raise ValueError(f"{key}: invalid official document")
    for key, rule in rules.items():
        check_dates(rule, "effectiveFrom", "effectiveTo", "verifiedAt")
        if (rule.get("ruleType") not in planning.RULE_TYPES or rule.get("lifecycle") not in RULE_LIFECYCLES
                or rule.get("legalStatus") not in LEGAL_STATES or rule.get("appliesTo") not in SCOPES
                or rule.get("documentId") not in documents or not planning.text(rule.get("planningAreaId"))
                or not isinstance(rule.get("evidence", {}), dict)
                or (rule.get("ruleType") == "far" and rule.get("farKind") not in planning.FAR_KEYS)):
            raise ValueError(f"{key}: invalid rule")
        if rule["lifecycle"] != "verified":
            continue
        doc = documents[rule["documentId"]]
        scope = rule["appliesTo"]
        if (scope == "unknown" or (scope == "building_complex" and not planning.text(rule.get("complexId")))
                or (scope == "parcel" and not planning.text(rule.get("scopeId")))):
            raise ValueError(f"{key}: exact rule scope is required")
        dates = [planning.date(value) for value in (rule.get("verifiedAt"), rule.get("effectiveFrom"), doc.get("effectiveFrom"))]
        if not all(dates) or not planning.verified_evidence(rule, doc, max(dates), include_expired=True):
            raise ValueError(f"{key}: insufficient verified evidence")
        if rule["legalStatus"] in ("current_effective", "future_conditional"):
            origin = rule.get("fromZone")
            example_current = {"scope": "whole_site", "zones": [origin]} if planning.text(origin) else None
            if planning._rule_value(rule, doc, example_current) is None:
                raise ValueError(f"{key}: missing or invalid rule value")
        replacements = rule.get("replacesRuleIds", [])
        if not isinstance(replacements, list):
            raise ValueError(f"{key}: replacements must be explicit rule IDs")
        for replaced in replacements:
            prior = rules.get(replaced)
            prior_doc = documents[prior["documentId"]] if prior else {}
            if (not prior or not planning.same_scope(rule, prior) or not prior_doc.get("effectiveFrom")
                    or rule["documentId"] == prior["documentId"]
                    or doc.get("supersedesDocumentId") != prior["documentId"]
                    or doc["issuingAuthority"] != prior_doc.get("issuingAuthority")
                    or doc["effectiveFrom"] <= prior_doc["effectiveFrom"]):
                raise ValueError(f"{key}: invalid partial amendment")
    return documents, rules


def compile_snapshot(manifest):
    as_of = planning.date(manifest.get("asOf"))
    areas = index(manifest.get("areas"), "areas")
    complexes = index(manifest.get("complexes"), "complexes")
    if not as_of or not areas or not complexes:
        raise ValueError("asOf, planning areas and complexes are required")
    boundaries = []
    for key, area in areas.items():
        check_dates(area, "validFrom", "validTo", "geometryAsOf")
        geom_day = planning.date(area.get("geometryAsOf"))
        parent = area.get("parentAreaId")
        if (area.get("type") not in planning.AREA_TYPES or area.get("status") not in AREA_STATES
                or not planning.text(area.get("name")) or not planning.text(area.get("jurisdictionCode"))
                or not planning.official_url(area.get("geometrySourceUrl")) or not geom_day or geom_day > as_of
                or (parent is not None and (parent == key or parent not in areas))):
            raise ValueError(f"{key}: invalid planning area")
        boundaries.append(geometry(area.get("geometry"), area.get("crs")))
    documents, rules = validate_registry(manifest)
    for area in areas.values():
        for pnu, proof in area.get("documentedWholeParcels", {}).items():
            document = documents.get(proof.get("documentId"), {})
            if (len(pnu) != 19 or not pnu.isascii() or not pnu.isdigit()
                    or document.get("reviewStatus") != "verified" or not planning.text(proof.get("section"))
                    or ("boundarySeamToleranceSqm" in proof and (
                        not planning.number(proof["boundarySeamToleranceSqm"], MAX_DOCUMENTED_PARCEL_SEAM)
                        or not planning.text(proof.get("boundarySeamNote"))))):
                raise ValueError(f"{area['id']}: invalid documented parcel scope")
    rules_by_area = defaultdict(list)
    for key, rule in sorted(rules.items()):
        area = areas.get(rule["planningAreaId"])
        if not area:
            raise ValueError(f"{key}: planning area does not exist")
        if rule.get("appliesTo") == "subarea" and (
            not area.get("parentAreaId") or rule.get("scopeId") != area["id"]
        ) and rule["lifecycle"] == "verified":
            raise ValueError(f"{key}: unverified subarea scope")
        if rule["lifecycle"] == "verified":
            rules_by_area[area["id"]].append(rule)
    matches = match_areas(list(areas.values()), boundaries, complexes, as_of=as_of)
    version = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()
    snapshot = {"schemaVersion": planning.VERSION, "sourceVersion": version, "asOf": as_of.isoformat(),
                "planningAreas": {key: {k: v for k, v in area.items() if k not in ("geometry", "crs")}
                                  for key, area in areas.items()},
                "planningDocuments": documents, "planningRules": dict(rules_by_area),
                "synthetic": manifest.get("synthetic") is True,
                "complexPlanningMatches": matches}
    planning.validate_snapshot(snapshot)
    return snapshot


def stage_candidates(registry, candidates):
    additions = index(candidates, "candidate rules")
    existing = index(registry.get("rules", []), "rules")
    for key in additions:
        if key in existing:
            raise ValueError(f"{key}: candidate ID exists")
    drafts = []
    for candidate in additions.values():
        draft = {**candidate, "lifecycle": "draft", "extractionMethod": "external_candidate"}
        for field in ("reviewer", "verifiedAt", "approvalConfirmed"):
            draft.pop(field, None)
        draft["conditions"] = [{**condition, "verified": False} for condition in draft.get("conditions", [])]
        drafts.append(draft)
    updated = {**registry, "rules": [*existing.values(), *drafts]}
    validate_registry(updated)
    registry.update(updated)
    return registry


def review_rule(registry, rule_id, *, decision, reviewer, review_date, reason):
    if decision not in ("verified", "rejected") or not all(map(planning.text, (reviewer, reason))):
        raise ValueError("valid review decision, reviewer and reason are required")
    if not planning.date(review_date) or planning.date(review_date) > dt.date.today():
        raise ValueError("invalid review date")
    _, rules = validate_registry(registry)
    rule = rules.get(rule_id)
    if not rule or rule["lifecycle"] not in ("draft", "reviewed"):
        raise ValueError("only draft or reviewed rules may receive a decision")
    rule = {**rule, "lifecycle": decision, "reviewer": reviewer}
    if decision == "verified":
        rule["verifiedAt"] = review_date
    rules[rule_id] = rule
    event = {"ruleId": rule_id, "decision": decision, "reviewer": reviewer,
             "reviewedAt": review_date, "reason": reason}
    updated = {**registry, "rules": list(rules.values()), "reviewLog": [*registry.get("reviewLog", []), event]}
    validate_registry(updated)
    registry.update(updated)
    return registry


def convert_shapefile(path, *, id_field, name_field, jurisdiction_field, area_type, source_url, as_of, encoding):
    import shapefile
    from shapely.geometry import mapping

    if not planning.official_url(source_url) or not planning.date(as_of):
        raise ValueError("official source URL and geometry reference date are required")
    from pyproj import CRS

    source = CRS.from_wkt(Path(path).with_suffix(".prj").read_text(encoding="utf-8-sig")).to_string()
    digests = {}
    for extension in (".shp", ".shx", ".dbf", ".prj"):
        with Path(path).with_suffix(extension).open("rb") as stream:
            digests[extension[1:]] = hashlib.file_digest(stream, "sha256").hexdigest()
    areas = []
    with shapefile.Reader(str(path), encoding=encoding) as reader:
        for record in reader.iterShapeRecords():
            values = record.record.as_dict()
            if any(not str(values[field] or "").strip() for field in (id_field, name_field, jurisdiction_field)):
                raise ValueError("missing official area ID, name or jurisdiction code")
            shape = geometry(record.shape.__geo_interface__, source, target=WGS84)
            areas.append({"id": str(values[id_field]).strip(), "name": str(values[name_field]).strip(),
                          "jurisdictionCode": str(values[jurisdiction_field]).strip(), "type": area_type,
                          "status": "unknown", "geometry": mapping(shape), "crs": WGS84,
                          "geometrySourceUrl": source_url, "geometryAsOf": as_of,
                          "originalCrs": source, "sourceFileHashes": digests})
    if not areas:
        raise ValueError("empty shapefile")
    index(areas, "converted areas")
    return areas


def write(path, payload):
    with store.exclusive_file_lock(path):
        store.write_json_atomically(path, payload, indent=None)


def install_snapshot(path, snapshot, *, allow_rollback=False):
    with store.exclusive_file_lock(path):
        previous = read(path) if path.exists() else {}
        if previous:
            planning.validate_snapshot(previous)
            if previous["asOf"] > snapshot["asOf"] and not allow_rollback:
                raise ValueError("a newer snapshot is already installed")
            if previous["sourceVersion"] == snapshot["sourceVersion"]:
                return 0
        areas = {key for key in set(previous.get("planningAreas", {})) | set(snapshot["planningAreas"])
                 if previous.get("planningAreas", {}).get(key) != snapshot["planningAreas"].get(key)
                 or previous.get("planningRules", {}).get(key) != snapshot["planningRules"].get(key)
                 or any(previous.get("planningDocuments", {}).get(rule["documentId"])
                        != snapshot["planningDocuments"].get(rule["documentId"])
                        for rule in snapshot["planningRules"].get(key, []))}
        before = previous.get("complexPlanningMatches", {})
        after = snapshot["complexPlanningMatches"]
        affected = sum(before.get(key) != after.get(key) or any(match["areaId"] in areas for match in after[key]["matches"])
                       for key in before.keys() | after.keys())
        store.write_json_atomically(path, snapshot, indent=None)
        return affected


def load_manifest(path, supplements=()):
    manifest = read(path)
    for supplement_path in supplements:
        extra = read(supplement_path)
        if not planning.date(extra.get("asOf")) or extra.get("synthetic", False) != manifest.get("synthetic", False):
            raise ValueError("incompatible planning supplement")
        manifest["asOf"] = max(manifest["asOf"], extra["asOf"])
        parents = index(manifest["areas"], "areas")
        for area_id, proof in extra.get("existingAreaParcelProofs", {}).items():
            existing = parents[area_id].setdefault("documentedWholeParcels", {})
            if existing.keys() & proof.keys():
                raise ValueError("duplicate existing area parcel proof")
            existing.update(proof)
        for key in ("areas", "complexes", "documents", "rules", "reviewLog"):
            manifest.setdefault(key, []).extend(extra.get(key, []))
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Compile and atomically install a complete snapshot")
    build.add_argument("manifest", type=Path)
    build.add_argument("--areas-from", type=Path, action="append", default=[])
    build.add_argument("--restore-older", action="store_true", help="Restore an archived, older manifest")
    output = build.add_mutually_exclusive_group(required=True)
    build.add_argument("--supplement", type=Path, action="append", default=[])
    output.add_argument("--output", type=Path)
    output.add_argument("--publish", action="store_true")
    convert = commands.add_parser("convert-shp", help="Convert one extracted SHP/SHX/DBF/PRJ layer")
    convert.add_argument("path", type=Path)
    for field in ("id-field", "name-field", "jurisdiction-field", "source-url", "as-of"):
        convert.add_argument("--" + field, required=True)
    convert.add_argument("--area-type", choices=sorted(planning.AREA_TYPES), required=True)
    convert.add_argument("--encoding", default="cp949")
    convert.add_argument("--output", type=Path, required=True)
    stage = commands.add_parser("stage", help="Import an external JSON array of unverified candidates")
    stage.add_argument("manifest", type=Path)
    stage.add_argument("candidates", type=Path)
    review = commands.add_parser("review", help="Record a human verification or rejection")
    review.add_argument("manifest", type=Path)
    review.add_argument("rule_id")
    review.add_argument("decision", choices=("verified", "rejected"))
    for key in ("reviewer", "review-date", "reason"):
        review.add_argument("--" + key, required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            manifest = load_manifest(args.manifest, args.supplement)
            for area_file in args.areas_from:
                manifest.setdefault("areas", []).extend(read(area_file))
            snapshot = compile_snapshot(manifest)
            if args.publish:
                shared_data.require_writer()
                if snapshot["synthetic"] and shared_data.mode() != "isolated":
                    raise ValueError("synthetic data may only be installed in isolated mode")
                path = shared_data.cache_path(planning.FILE)
            else:
                path = args.output
            if path.resolve() == args.manifest.resolve():
                raise ValueError("output must differ from the source manifest")
            affected = install_snapshot(path, snapshot, allow_rollback=args.restore_older)
            print(json.dumps({"sourceVersion": snapshot["sourceVersion"], "areas": len(snapshot["planningAreas"]),
                              "complexes": len(snapshot["complexPlanningMatches"]), "affectedComplexes": affected, "output": str(path)}))
        elif args.command == "convert-shp":
            data = vars(args).copy()
            output_path = data.pop("output")
            data.pop("command")
            if output_path.resolve() in {args.path.with_suffix(ext).resolve() for ext in (".shp", ".shx", ".dbf", ".prj")}:
                raise ValueError("output must differ from the shapefile inputs")
            write(output_path, convert_shapefile(**data))
        else:
            with store.exclusive_file_lock(args.manifest):
                registry = read(args.manifest)
                updated = (stage_candidates(registry, read(args.candidates)) if args.command == "stage"
                           else review_rule(registry, args.rule_id, decision=args.decision, reviewer=args.reviewer,
                                            review_date=args.review_date, reason=args.reason))
                store.write_json_atomically(args.manifest, updated)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, shared_data.SharedDataError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
