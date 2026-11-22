"""Build a traceable local criteria sidecar from public rules and source proofs."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import re


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source-root", type=Path, required=True)
    p.add_argument("--research", type=Path, required=True)
    p.add_argument("--census", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--day", default=dt.date.today().isoformat())
    a = p.parse_args()
    root = a.source_root / "pipeline/cache/shared_source/current"
    municipal = json.loads((a.research / "municipal-criteria.json").read_text())
    old_rules = json.loads((a.source_root / "data/reconstruction_ordinances.json").read_text())["records"]
    for province, entry in old_rules.items():
        for city, rule in (entry.get("municipalities") or {province: entry}).items():
            key = province + "|" + city if "municipalities" in entry else province
            row = municipal["municipalities"].get(key, {})
            if row.get("status") != "verified" or row.get("effectiveAt") != rule.get("effectiveAt"):
                continue
            for zone, baseline in rule.get("zones", {}).items():
                parsed = row["zones"].get(zone)
                if parsed:
                    value = baseline["floorAreaRatio"]
                    if parsed.get("floorAreaRatio") == value or "공동주택" in parsed.get("floorAreaRatioText", "") and re.search(rf"\b{value:g}\s*(?:퍼센트|%)", parsed["floorAreaRatioText"]):
                        parsed["apartmentFloorAreaRatio"] = value
                        for field in ("reconstructionFloorAreaRatio", "reconstructionRequirements"):
                            if field in baseline:
                                parsed[field] = baseline[field]
    # Seoul's ordinary industrial-zone FAR is not the ordinary apartment FAR.
    seoul = municipal["municipalities"].get("서울특별시", {})
    if seoul.get("status") == "verified" and seoul.get("effectiveAt") == "2026-07-13":
        industrial = seoul.get("zones", {}).get("준공업지역")
        if industrial:
            industrial.update(apartmentFloorAreaRatio=250,
                              apartmentFarClause="제50조제2호가목",
                              useQualification="공동주택 일반 기준은 250%. 공공시설 제공 등에 따른 완화는 별도 계획·조건이 필요해요.")
    primary = json.loads((root / "building_register_records.json").read_text())["records"]
    cross = json.loads((root / "building_register_crosschecks.json").read_text())["records"]
    proofs = {}
    count = 0
    with gzip.open(a.census, "rt") as f:
        for line in f:
            item = json.loads(line)
            count += 1
            e, m = item["entity"], item["model"]
            profile, ref = m.get("profile") or {}, m.get("planningReference") or {}
            if not (profile.get("scope") == "whole_registered_site" and profile.get("status") in ("ready", "partial")
                    and profile.get("registerId") and profile.get("landAreaSqm")
                    and profile["landAreaSqm"] == ref.get("parcelAreaSqm") and ref.get("pnu")):
                continue
            key = str(e["apartmentId"])
            found = None
            for entry in (primary.get(key, {}), cross.get(key, {})):
                snap = entry.get("snapshot") or {}
                for record in snap.get("records") or []:
                    if (str(record.get("mgmBldrgstPk")) == str(profile["registerId"])
                            and record.get("bylotCnt") is not None
                            and str(record["bylotCnt"]).strip() in ("0", "0.0")
                            and profile.get("fetchedAt") == snap.get("fetchedAt")):
                        found = snap, record
            if not found:
                continue
            snap, record = found
            proofs[key] = {"identity": {k: e.get(k) for k in ("apartmentId", "province", "district", "legalDong", "jibun")},
                           "basis": "one_registered_parcel_zero_attached_exact_area", "attachedParcelCount": 0,
                           "pnu": ref["pnu"], "landAreaSqm": profile["landAreaSqm"], "registerId": profile["registerId"],
                           "zoneNames": ref.get("zoneNames") or [], "checkedAt": a.day,
                           "registerFetchedAt": snap.get("fetchedAt"), "parcelCheckedAt": ref.get("checkedAt"),
                           "registerSourceUrl": snap.get("sourceUrl"), "parcelSourceUrl": ref.get("sourceUrl"),
                           "registerRecordSha256": hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()}
    parcel_path = a.research / "parcel-research.json"
    parcels = json.loads(parcel_path.read_text()).get("records", {}) if parcel_path.exists() else {}
    result = {**municipal, "siteProofs": proofs, "parcelResearch": parcels,
              "sourceCatalogueCount": count, "sourceGeneration": root.resolve().name,
              "nationalRules": {"checkedAt": a.day, "validFrom": "2026-11-19", "validThrough": "2027-03-08",
                                "unitIncreasePercent": 15, "housingArticle": "주택법 제2조제25호·제68조",
                                "futureAmendmentEffectiveAt": "2027-03-09",
                                "futureAmendmentNotApplied": "85㎡ 초과 세대 분할의 5% 추가 증가는 시행 전이라 현재 한도에 넣지 않음"},
              "remodelingAgeRules": {
                  "서울특별시": {"thresholdYears": 15, "checkedAt": a.day, "sourceUrl": "https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=1404446"},
                  "경기도": {"thresholdYears": 15, "checkedAt": a.day, "sourceUrl": "https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=2178365"},
                  "인천광역시": {"thresholdYears": 15, "checkedAt": a.day, "sourceUrl": "https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=1937105"}},
              "reconstructionAgeRules": {
                  "서울특별시": {"thresholdYears": 30, "checkedAt": a.day,
                             "sourceUrl": "https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=2130189"}}}
    a.output.parent.mkdir(exist_ok=True, parents=True)
    a.output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({"catalogue": count, "municipalities": len(municipal["municipalities"]),
                      "wholeSiteProofs": len(proofs), "parcelAttempts": len(parcels)}))


if __name__ == "__main__":
    main()
