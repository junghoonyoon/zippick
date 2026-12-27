"""Batch measure existing sites against mapped rail-platform polygons, in metres."""
import argparse
from collections import Counter
import datetime as dt
import gzip
import json
from pathlib import Path

import shapely
from shapely.strtree import STRtree

import apartment_reconstruction as reconstruction
import apartment_development
import building_register_identity
import building_register_crosscheck
import building_register_single_site
import config
import kakao_station_distances
import real_estate_search
import shared_data
from redevelopment_planning import official_url
from redevelopment_planning_batch import cadastral_parcels
from redevelopment_planning_import import geometry as project_geometry
from station_site_overlap import PATH, VERSION, RADIUS_METERS, key_for

REVIEWED = config.ROOT / "data/station_site_overlaps_reviewed_parcels.json"
TO_METRES = "EPSG:5179"
SUPPORTED_ARCHIVE_CODES = {"11", "28", "41"}


def projected(geometry, crs):
    return project_geometry(geometry, crs, target=TO_METRES)


def station_index(source):
    platforms = []
    names = []
    for row in source["features"]:
        geometry = projected(row["geometry"], "EPSG:4326")
        if geometry.is_empty or not geometry.is_valid or geometry.area <= 0:
            continue
        platforms.append(geometry.buffer(RADIUS_METERS, quad_segs=48))
        props = row["properties"]
        name = props.get("stationName")
        names.append(name if name and len(name) <= 40 else None)
    if not platforms:
        raise ValueError("no railway platform polygons")
    return STRtree(platforms), names


def measure(site, index, names):
    indices = index.query(site, predicate="intersects")
    if not len(indices):
        return None
    covered = site.intersection(shapely.union_all(index.geometries[indices])).area
    if covered <= 0:
        return None
    ratio = covered / site.area
    # Keep tiny overlaps and the exact side of the 50% threshold clear.
    rounded = round(min(100, ratio * 100), 2)
    if ratio < .5 and rounded == 50:
        rounded = 49.99
    if rounded == 100 and ratio < 1 - 1e-9:
        rounded = 99.99
    return {"percent": rounded, "atLeastHalf": bool(ratio >= .5),
            "siteAreaSqm": round(site.area, 1), "overlapSqm": round(covered, 1),
            "stationNames": sorted({names[i] for i in indices if names[i]})[:4]}


def _read_shared(filename):
    with shared_data.cache_path(filename).open(encoding="utf-8") as stream:
        return json.load(stream)["records"]


def _pnu(parcel):
    return (parcel["sigunguCd"] + parcel["bjdongCd"] + str(int(parcel["platGbCd"]) + 1)
            + parcel["bun"] + parcel["ji"])


def archive_inputs():
    return json.loads((config.ROOT / "data/reconstruction_shared_site_sources.json").read_text(encoding="utf-8"))


def _fresh(value, day):
    try:
        return 0 <= (day - dt.date.fromisoformat(str(value)[:10])).days <= 180
    except ValueError:
        return False


def site_evidence(entity, register_records, crosschecks, planning_records, sources, reviewed, day):
    pnus = building_register_identity.pnu_variants(entity, reconstruction.parcel(entity), day=day)
    if not pnus and entity.get("zoneOnly"):
        pnu = str(entity.get("pnu") or "")
        if len(pnu) == 19 and pnu.isdecimal():
            pnus = [pnu]
    if not pnus:
        return [], None
    manual = reviewed.get(str(entity.get("apartmentId") or ""))
    if manual and key_for(manual["identity"]) == key_for(entity) and _fresh(manual.get("checkedAt"), day):
        return pnus, {"parcels": manual["parcels"], "sourceUrl": manual["sourceUrl"]}
    apt_id = str(entity.get("apartmentId") or "")
    entry = reconstruction.register_entry(entity, register_records, day=day) or {}
    profile = reconstruction.profile(entity, entry)
    cross = crosschecks.get(str(entity.get("apartmentId") or "")) or {}
    if profile.get("scope") != "whole_registered_site" or not _fresh(profile.get("fetchedAt"), day):
        context = planning_records.get(apt_id) or {}
        reference = None
        if key_for(context.get("identity") or {}) == key_for(entity) and context.get("parcelReference"):
            reference = {**context["parcelReference"], "kind": "parcel_zoning"}
        title = building_register_single_site.profile(
            entity, reconstruction.parcel(entity), cross, day=day, parcel_reference=reference)
        if title and title.get("scope") == "whole_registered_site":
            main = _pnu(cross["snapshot"]["parcel"])
            return pnus, {"parcels": {main: title["landAreaSqm"]}, "sourceUrl": title["sourceUrl"]}
        return pnus, None
    main = _pnu(profile["registeredParcel"])
    if key_for(cross.get("identity") or {}) == key_for(entity):
        proved = building_register_crosscheck._site_land(entity, profile, cross, day)
        if proved:
            return pnus, {"parcels": {r["pnu"]: float(r["parcelAreaSqm"]) for r in proved[1]},
                          "sourceUrl": profile["sourceUrl"]}
    if profile.get("singleRegisteredParcel"):
        # The exact whole-site recap ties the recorded sole parcel to this unit
        # count. Reconcile a recorded land area with the map when available.
        return pnus, {"parcels": {main: profile.get("landAreaSqm")}, "sourceUrl": profile["sourceUrl"]}
    attached = sources.get("attachedParcels", {}).get(main, {})
    members = attached.get("pnus") or []
    if (_fresh(sources.get("archiveAsOf"), day) and attached.get("registerId") == profile["registerId"]
            and isinstance(attached.get("count"), int) and len(set(members)) == len(members) == attached["count"] + 1
            and main in members):
        return pnus, {"parcels": dict.fromkeys(members), "areaSqm": profile.get("landAreaSqm"),
                      "sourceUrl": profile["sourceUrl"]}
    return pnus, None


def choose_site(pnus, evidence, parcels):
    if evidence and all(pnu in parcels for pnu in evidence["parcels"]):
        sites = [parcels[pnu][0] for pnu in evidence["parcels"]]
        site = shapely.union_all(sites)
        sum_area = sum(part.area for part in sites)
        expected_area = evidence.get("areaSqm")
        # Do not silently add overlapping polygons or use a differently sized site.
        if (sum_area - site.area <= max(5, sum_area * .01)
                and all(expected is None or abs(parcels[pnu][0].area - expected) <= max(10, expected * .025)
                        for pnu, expected in evidence["parcels"].items())
                and (not expected_area or abs(site.area - expected_area) <= max(10, expected_area * .025))):
            days = {parcels[pnu][1] for pnu in evidence["parcels"]}
            return site, {"scope": "whole_site", "parcelCount": len(sites), "cadastreAsOf": min(days),
                          "siteSourceUrl": evidence["sourceUrl"]}
    for pnu in reversed(pnus):
        if pnu in parcels:
            shape_and_day = parcels[pnu]
            return shape_and_day[0], {"scope": "representative_parcel", "parcelCount": 1,
                                     "cadastreAsOf": shape_and_day[1]}
    return None, {}


def build(cadastre_paths, platform_data, day):
    archive_codes = {path.name.split("_")[2] for path in cadastre_paths}
    if not SUPPORTED_ARCHIVE_CODES <= archive_codes:
        raise ValueError("서울·경기·인천 연속지적도 파일 3개가 필요해요.")
    if not _fresh(platform_data.get("asOf"), day):
        raise ValueError("승강장 도형 기준일을 확인해 주세요.")
    if shared_data.status()["status"] not in ("primary", "ready"):
        raise ValueError("운영 공용 원본 연결 상태를 먼저 확인해 주세요.")
    registers = _read_shared(reconstruction.FACT_FILE)
    cross = _read_shared("building_register_crosschecks.json")
    planning = _read_shared(reconstruction.PLANNING_FILE)
    reviewed = json.loads(REVIEWED.read_text(encoding="utf-8"))
    sources = archive_inputs()
    if any(not row["parcels"] or dt.date.fromisoformat(row["checkedAt"]) > day
           or not all(len(pnu) == 19 and pnu.isdecimal() and area > 0 for pnu, area in row["parcels"].items())
           or (not official_url(row["sourceUrl"]) and row["sourceUrl"] != "https://heyzip.kr/building/1135010500101730001")
           for row in reviewed.values()):
        raise ValueError("확인한 단지의 전체 필지 자료를 검증하지 못했어요.")
    master = real_estate_search.APARTMENT_MASTER
    master_ids = {row.get("apartmentId") for row in master}
    catalog = [*master, *(row for apt_id, row in apartment_development.zone_only_entities().items()
                          if apt_id not in master_ids)]
    keys = Counter(key_for(e) for e in catalog if not e.get("aggregate") and not e.get("sectionIdentity"))
    inputs = {}
    counts = Counter()
    for entity in catalog:
        if entity.get("aggregate") or entity.get("sectionIdentity"):
            counts["ambiguous_site"] += 1
            continue
        key = key_for(entity)
        if not key:
            counts["identity_missing"] += 1
            continue
        if keys[key] != 1:
            counts["ambiguous_site"] += 1
            continue
        pnus, evidence = site_evidence(entity, registers, cross, planning, sources, reviewed, day)
        inputs[key] = (entity, pnus, evidence)
    wanted = {pnu for _, pnus, evidence in inputs.values()
              for pnu in list(pnus) + list((evidence or {}).get("parcels") or [])}
    print(f"Catalogue {len(catalog)}, distinct valid keys {len(inputs)}, requested plots {len(wanted)}", flush=True)
    raw = cadastral_parcels(cadastre_paths, wanted)
    parcels = {pnu: (projected(row["geometry"], row["crs"]), row["asOf"]) for pnu, row in raw.items()}
    print(f"Loaded {len(parcels)} parcel geometries", flush=True)
    index, names = station_index(platform_data)
    lookup_station = kakao_station_distances.cached_station_lookup()
    records = {}
    for key, (entity, pnus, evidence) in inputs.items():
        site, scope = choose_site(pnus, evidence, parcels)
        if site is None:
            status = ("parcel_identity_missing" if not pnus else
                      "cadastre_region_missing" if all(pnu[:2] not in archive_codes for pnu in pnus) else "parcel_missing")
            records[key] = {"status": status}
            counts[status] += 1
            continue
        result = measure(site, index, names)
        if result:
            status = "measured"
            counts[f"{status}_{scope['scope']}"] += 1
        else:
            station = lookup_station(entity) or {}
            distance = station.get("nearestStationDistance")
            status = "platform_unmapped_nearby" if isinstance(distance, (float, int)) and distance <= 500 else "no_overlap_in_map"
            counts[status] += 1
        records[key] = {"status": status, **scope, **(result or {})}
    if sum(counts.values()) != len(catalog):
        raise ValueError("단지 검사 집계가 맞지 않아요.")
    return {"version": VERSION, "builtAt": day.isoformat(), "platformAsOf": platform_data["asOf"],
            "platformCount": len(names), "catalogueCount": len(catalog), "counts": dict(sorted(counts.items())),
            "records": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cadastre", type=Path, action="append", required=True)
    parser.add_argument("--platforms", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=PATH)
    parser.add_argument("--as-of", type=dt.date.fromisoformat, default=dt.date.today())
    args = parser.parse_args()
    snapshot = build(args.cadastre, json.loads(args.platforms.read_text(encoding="utf-8")), args.as_of)
    data = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    temp = args.output.with_name(args.output.name + ".tmp")
    temp.write_bytes(gzip.compress(data, mtime=0))
    temp.replace(args.output)
    print(snapshot["counts"], flush=True)


if __name__ == "__main__":
    main()
