"""Compare reconstruction gaps with the public archive and route source conflicts."""
import argparse
from collections import Counter, defaultdict
import datetime as dt
import json
from pathlib import Path

import apartment_reconstruction as reconstruction
from building_register_identity import parcel_key
from evaluate_reconstruction_ai import catalogue
from import_building_register_bulk import read_recap_archive, SOURCE_URL
from redevelopment_planning import with_planning
import persistent_json_store
import real_estate_search
import shared_data
import typesafe_jev


REVIEW_ROUTES = {
    "verified_current_far_missing": "missing_register_area",
    "building_source_unavailable": "register_scope",
    "current_far_scope_differs": "register_scope",
    "mixed_or_proposed_zoning": "zone_geometry",
    "verified_zoning_missing": "zone_geometry",
    "aggregate_identity": "register_scope",
}


def row_evidence(model, assessment):
    regulatory = model.get("aiReview", {}).get("regulatoryComparison", {})
    profile = model.get("profile", {})
    reference = assessment.get("referenceScenario") or {}
    return {
        "profileStatus": profile.get("status"),
        "profileReason": profile.get("reason"),
        "registerLandAreaSqm": profile.get("landAreaSqm"),
        "registerFarFloorAreaSqm": profile.get("floorAreaForRatioSqm"),
        "registeredHouseholds": reference.get("registerHouseholds", profile.get("households")),
        "siteHouseholds": reference.get("residentialHouseholds"),
        "zoning": regulatory.get("parcel", {}).get("zones", []),
        "proposedZone": reference.get("proposed", False),
        "candidateBasis": reference.get("method"),
    }


def audit_shared_sites(as_of, output, source):
    by_parcel = defaultdict(list)
    for entity in real_estate_search.APARTMENT_MASTER:
        if not entity.get("apartmentId") or entity.get("aggregate") or entity.get("sectionIdentity"):
            continue
        if parcel := reconstruction.register_lookup_parcel(entity):
            key = parcel_key(parcel)
            by_parcel[key[:10] + str(int(key[10]) + 1) + key[11:]].append(entity)
    groups = {pnu: entities for pnu, entities in by_parcel.items() if len(entities) > 1}
    results, outcomes, reasons = [], Counter(), Counter()
    for pnu, entities in sorted(groups.items()):
        for entity in entities:
            model = with_planning(reconstruction.analyze(entity, day=as_of), entity, day=as_of)
            assessment = model["statutoryAssessment"]
            shared = assessment.get("sharedSite") or {}
            outcome = ("shared_" if shared else "individual_") + assessment["status"]
            outcomes[outcome] += 1
            if reason := assessment.get("reasonCode"):
                reasons[reason] += 1
            results.append({
                "identity": model["identity"], "name": entity["name"], "pnu": pnu,
                "outcome": outcome, "reasonCode": reason, "reason": assessment["reason"],
                "currentFar": assessment.get("currentFar"), "targetFar": assessment.get("targetFar"),
                "stars": assessment.get("stars"), "headline": assessment["headline"],
                "verifiedParcels": len(shared.get("verifiedParcels", [])),
                "parcelCount": shared.get("parcelCount"),
            })
    summary = {"asOf": str(as_of), "sourceRevision": source.get("revision"),
               "representativeParcels": len(by_parcel), "sharedParcelCandidates": len(groups),
               "complexesAudited": len(results), "outcomes": dict(outcomes), "reasons": dict(reasons)}
    persistent_json_store.write_json_atomically(output, {"summary": summary, "records": results})
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def audit_reports(as_of, output, source, *, mixed_only):
    entities, excluded = catalogue(real_estate_search)
    results, outcomes, result_types = [], Counter(), Counter()
    for index, entity in enumerate(entities, 1):
        model = reconstruction.analyze(entity, day=as_of)
        assessment = model["statutoryAssessment"]
        if not mixed_only or assessment.get("mixedZoning"):
            model = with_planning(model, entity, day=as_of)
            assessment = model["statutoryAssessment"]
            reference = assessment.get("referenceScenario") or {}
            planning = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
            outcome = assessment.get("reasonCode") or assessment["basis"]
            outcomes[outcome] += 1
            preliminary = assessment.get("preliminaryReview") or {}
            result_type = ("rated" if assessment.get("stars") is not None and assessment.get("headline")
                           else preliminary.get("kind") if preliminary.get("headline") else "missing")
            result_types[result_type] += 1
            results.append({
                "name": entity["name"], "identity": model["identity"], "resultType": result_type,
                "province": entity.get("province"), "district": entity.get("district"),
                "legalDong": entity.get("legalDong"), "jibun": entity.get("jibun"),
                "remodelingAge": (model.get("aiReview") or {}).get("remodelingAge"),
                "pnu": (assessment.get("zoningSource") or {}).get("pnu")
                      or (assessment.get("sharedSite") or {}).get("pnu")
                      or (reference.get("pnu")),
                "status": assessment["status"], "basis": assessment["basis"], "scope": assessment.get("scope"),
                "currentFar": assessment.get("currentFar"), "targetFar": assessment.get("targetFar"),
                "stars": assessment.get("stars"), "headline": assessment["headline"], "reason": assessment["reason"],
                "reasonCode": assessment.get("reasonCode"), "preliminaryReview": assessment.get("preliminaryReview"),
                "zoneAreasSqm": reference.get("zoneAreasSqm"),
                "zoneSharesPercent": reference.get("zoneSharesPercent"), "zoneLimits": reference.get("zoneLimits"),
                "zoningSources": reference.get("sources"),
                "plan": {"status": planning.get("status"), "far": planning.get("far"),
                         "decisionTrace": planning.get("decisionTrace")},
            })
        if index % 4000 == 0:
            print(json.dumps({"processed": index, "resultTypes": dict(result_types)}), flush=True)
    summary = {"asOf": str(as_of), "sourceRevision": source.get("revision"), "catalogue": len(entities),
               "excluded": excluded, "complexesAudited": len(results), "mixedOnly": mixed_only,
               **({"mixed": len(results)} if mixed_only else {}), "resultTypes": dict(result_types),
               "rated": sum(row["stars"] is not None for row in results),
               "verifiedCurrentFar": sum(row["currentFar"] is not None for row in results),
               "screeningOutcomes": dict(Counter(row["preliminaryReview"]["outcome"] for row in results if row["preliminaryReview"])),
               "screeningCurrentSources": dict(Counter((row["preliminaryReview"].get("current") or {}).get("quality", "missing")
                                                       for row in results if row["preliminaryReview"])),
               "outcomes": dict(outcomes)}
    persistent_json_store.write_json_atomically(output, {"summary": summary, "records": results})
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if not mixed_only and result_types["missing"]:
        raise SystemExit("Some apartment reports have no visible reconstruction result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recap", type=Path)
    parser.add_argument("--reference-month")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--shared-site-only", action="store_true",
                      help="audit active complexes that have the same representative parcel")
    mode.add_argument("--mixed-zones", action="store_true",
                      help="audit mixed zoning across the full apartment catalogue")
    mode.add_argument("--all-reports", action="store_true",
                      help="check every reportable apartment identity using the report calculation")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--as-of", type=dt.date.fromisoformat, default=dt.date.today())
    parser.add_argument("--jev-limit", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.jev_limit <= 48:
        parser.error("--jev-limit accepts 0 through 48")
    source = shared_data.status()
    if source.get("status") != "ready" or not shared_data.read_only():
        raise SystemExit("A current read-only shared snapshot is required")
    if args.shared_site_only:
        audit_shared_sites(args.as_of, args.output, source)
        return
    if args.mixed_zones or args.all_reports:
        audit_reports(args.as_of, args.output, source, mixed_only=args.mixed_zones)
        return
    if not args.recap or not args.reference_month:
        parser.error("--recap and --reference-month are required for the full archive audit")
    ref_date = dt.date.fromisoformat(args.reference_month + "-01")
    if not 0 <= (args.as_of - ref_date).days <= 180:
        parser.error("archive reference month must be current")
    entities, excluded = catalogue(real_estate_search)
    parcels = {entity["apartmentId"]: reconstruction.register_lookup_parcel(entity) for entity in entities}
    rows, archive_size = read_recap_archive(args.recap, {parcel_key(p) for p in parcels.values() if p})
    print(json.dumps({"catalogue": len(entities), "archiveRows": archive_size, "referenceMonth": args.reference_month}), flush=True)
    result, outcomes, archive_outcomes, samples = [], Counter(), Counter(), {}
    for index, entity in enumerate(entities, 1):
        model = reconstruction.analyze(entity, day=args.as_of)
        assessment = model["statutoryAssessment"]
        derived = assessment.get("currentFarSource")
        scope = assessment.get("referenceScenario")
        reason = assessment.get("reasonCode")
        outcome = "verified_register_calculation" if derived else "ready" if assessment["status"] == "ready" else "reference_only" if scope else "review"
        outcomes[outcome] += 1
        if outcome != "ready":
            parcel = parcels[entity["apartmentId"]]
            record = rows.get(parcel_key(parcel), []) if parcel else []
            archive = None
            if record:
                archive = reconstruction.profile(entity, {"snapshot": {"recordType": "recap", "parcel": parcel,
                    "sourceUrl": SOURCE_URL, "fetchedAt": ref_date.isoformat(), "totalCount": len(record), "records": record}})
            archive_status = (archive or {}).get("status") or "no_parcel_record"
            archive_outcomes[archive_status] += 1
            evidence = row_evidence(model, assessment)
            row = {"identity": model["identity"], "name": entity["name"], "pnu": (model.get("aiReview", {}).get("regulatoryComparison", {}).get("parcel") or {}).get("pnu"),
                   "outcome": outcome, "reasonCode": reason, "reason": assessment.get("reason"),
                   "reviewRoute": REVIEW_ROUTES.get(reason),
                   "referenceScenario": scope, "sourceBasis": derived, "evidence": evidence, "archiveMatch": archive_status,
                   "archiveVerifiedFAR": (archive or {}).get("floorAreaRatio"),
                   "archiveNeedsRecheck": bool(0 < ((archive or {}).get("floorAreaRatio") or 0) <= 1800 and outcome != "verified_register_calculation")}
            result.append(row)
            if reason and args.jev_limit:
                bucket = samples.setdefault(reason, [])
                if len(bucket) < args.jev_limit:
                    bucket.append(row)
        if index % 2000 == 0:
            print(json.dumps({"processed": index, "outcomes": dict(outcomes)}), flush=True)
    if args.jev_limit:
        group = []
        for pos in range(args.jev_limit):
            group.extend(bucket[pos] for bucket in samples.values() if pos < len(bucket))
        group = group[:args.jev_limit]
        replies = typesafe_jev.review_reconstruction_paths([{"kind": "reconstruction-gap-evidence-v1",
            "schemes": ["scope"], "evidence": r["evidence"]} for r in group])
        for index, row in enumerate(group):
            answer = replies.get("reviews", {}).get(f"item_{index}_scope")
            if answer:
                row["jevReview"] = answer
                choice = answer["choice"]
                if (choice != "other_evidence" and answer["confidence"] >= 0.75
                        and answer["probabilities"].get(choice, 0) >= 0.8):
                    row["reviewRoute"] = choice
                    row["reviewRouteSource"] = "jev"
        jev = {"submitted": len(group), "answered": len(replies.get("reviews", {})), "status": replies.get("status"),
               "model": replies.get("model"), "usage": replies.get("usage"), "reason": replies.get("reason"),
               "routesAdopted": sum(r.get("reviewRouteSource") == "jev" for r in group)}
    else:
        jev = {"submitted": 0}
    summary = {"asOf": str(args.as_of), "sourceRevision": source.get("revision"), "catalogue": len(entities),
               "excluded": excluded, "archiveSource": SOURCE_URL, "archiveMonth": args.reference_month,
               "archiveRows": archive_size, "outcomes": dict(outcomes), "archiveMatches": dict(archive_outcomes),
               "archiveVerificationCandidates": sum(r["archiveNeedsRecheck"] for r in result),
               "reasons": dict(Counter(row["reasonCode"] for row in result if row["reasonCode"])),
               "zoneGeometry": dict(Counter((row["referenceScenario"] or {})["boundaryStatus"] for row in result
                                           if "boundaryStatus" in (row["referenceScenario"] or {}))), "jev": jev}
    persistent_json_store.write_json_atomically(args.output, {"summary": summary, "records": result})
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
