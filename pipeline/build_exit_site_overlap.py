"""Recheck unresolved station overlap records using public railway exits and cadastral sites."""

import argparse
from collections import Counter
from datetime import date
import csv
import gzip
import json
from pathlib import Path
import re

import shapely
from shapely.geometry import Point
from shapely.strtree import STRtree

import apartment_identity
import apartment_development
import build_station_site_overlap as sites
import kakao_station_distances
import real_estate_search
from redevelopment_planning_import import projector
from station_site_overlap import EXIT_PATH, PATH, RADIUS_METERS, key_for

OSM_SOURCE = "https://www.openstreetmap.org/copyright"
WALK_SOURCE = "https://data.seoul.go.kr/dataList/OA-21208/S/1/datasetView.do"
UNDERGROUND_SOURCE = "https://data.seoul.go.kr/dataList/OA-21213/S/1/datasetView.do"
UNRESOLVED = {"no_overlap_in_map", "platform_unmapped_nearby"}
# Distant sites get a map estimate only when their full boundary is known.
# Locations within this distance still need checks for missing exits.
STATION_REVIEW_METERS = 750


def read_snapshot(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def station_name(value):
    return re.sub(r"\s+", "", value.split("(", 1)[0]).removesuffix("역")


def seoul_points(path, source, station_index, station_names, project):
    with path.open(encoding="cp949", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = {"노드링크 유형", "노드 WKT", "노드 유형 코드"}
        if not fields <= set(reader.fieldnames or ()):
            raise ValueError(f"Unexpected Seoul dataset columns: {path.name}")
        if source == UNDERGROUND_SOURCE and "지하철역명" not in reader.fieldnames:
            raise ValueError("Expected the Seoul railway underpass dataset")
        for row in reader:
            # 서울시 도보네트워크 유형코드 1 means a subway exit.
            if row["노드링크 유형"] != "NODE" or row["노드 유형 코드"] != "1":
                continue
            point = shapely.from_wkt(row["노드 WKT"])
            if point.geom_type != "Point" or point.is_empty:
                raise ValueError(f"Invalid exit point: {path.name}")
            name = station_name(row.get("지하철역명") or "")
            nearby = station_index.query(Point(*project(point.x, point.y)), predicate="dwithin", distance=400)
            # Some nodes in the pedestrian layer are labelled as exits hundreds
            # of metres from the railway. Check the station before adding them.
            if any(not name or station_names[i] == name for i in nearby):
                yield (point.x, point.y), source


def exit_index(osm, buildings, walk, underground, station_index, station_names):
    project = projector("EPSG:4326", sites.TO_METRES)
    features = [(row["geometry"]["coordinates"], OSM_SOURCE)
                for dataset in (osm, buildings) for row in dataset["features"]]
    features.extend(seoul_points(walk, WALK_SOURCE, station_index, station_names, project))
    features.extend(seoul_points(underground, UNDERGROUND_SOURCE, station_index, station_names, project))
    locations = {}
    for (x, y), source in features:
        if not (124 <= x <= 132 and 32 <= y <= 40):
            raise ValueError("Exit coordinates must use longitude and latitude")
        locations.setdefault((x, y), set()).add(source)
    points = [Point(*project(x, y)) for x, y in locations]
    if len(points) < 4000:
        raise ValueError("Exit inventory is incomplete")
    return STRtree([point.buffer(RADIUS_METERS, quad_segs=48) for point in points]), list(locations.values())


def measure(site, index, sources):
    indices = index.query(site, predicate="intersects")
    overlaps = [(int(i), index.geometries[i]) for i in indices
                if site.intersection(index.geometries[i]).area > 0]
    if not overlaps:
        return None
    area = site.intersection(shapely.union_all([shape for _, shape in overlaps])).area
    ratio = min(1, area / site.area)
    percent = round(100 * ratio, 2)
    if ratio < .5 and percent == 50:
        percent = 49.99
    if ratio > .5 and percent == 50:
        percent = 50.01
    if ratio < 1 - 1e-9 and percent == 100:
        percent = 99.99
    return {"status": "measured_exit", "percent": percent, "atLeastHalf": ratio >= .5,
            "overHalf": ratio > .5, "overlapSqm": round(area, 1),
            "sourceUrls": sorted({url for i, _ in overlaps for url in sources[i]})}


def catalogue():
    entities = list(real_estate_search.APARTMENT_MASTER)
    ids = {row.get("apartmentId") for row in entities}
    entities.extend(row for k, row in apartment_development.zone_only_entities().items() if k not in ids)
    return {key_for(row): row for row in entities if not row.get("aggregate") and not row.get("sectionIdentity")}


def boundary_name(value):
    return re.sub(r"아파트$", "", re.sub(r"[^가-힣a-z0-9]", "", str(value or "").casefold()))


def mapped_boundaries(path):
    features = json.loads(path.read_text())
    geometries = [sites.projected(feature["geometry"], "EPSG:4326") for feature in features]
    return STRtree(geometries), features


def mapped_site(parcel, entity, boundaries):
    index, features = boundaries
    names = {boundary_name(entity.get("name"))}
    names.update(boundary_name(alias) for alias in entity.get("aliases") or []
                 if not apartment_identity.phase_conflicts(entity.get("name"), alias))
    names = {name for name in names if len(name) >= 3}
    if not names:
        return None
    matches = []
    for i in index.query(parcel, predicate="intersects"):
        shape = index.geometries[i]
        feature = features[i]
        if (boundary_name(feature["name"]) in names and parcel.area * .97 <= shape.area <= parcel.area * 12
                and parcel.intersection(shape).area >= parcel.area * .97):
            matches.append((shape, f"https://www.openstreetmap.org/{feature['kind']}/{feature['osmId']}",
                            (feature["kind"], feature["osmId"])))
    return matches[0] if len(matches) == 1 else None


def exit_result_quality(row):
    status = row.get("status")
    scope = row.get("scope")
    if status == "measured_exit":
        return {"whole_site": 50, "mapped_site": 40, "representative_parcel": 30}.get(scope, 0)
    if status == "estimated_no_overlap":
        return {"whole_site": 20, "mapped_site": 10}.get(scope, 0)
    return {"exit_coverage_unverified": 5, "whole_site_missing": 2, "site_missing": 1}.get(status, 0)


def work_inputs(targets, entities, day):
    registers = sites._read_shared(sites.reconstruction.FACT_FILE)
    crosschecks = sites._read_shared("building_register_crosschecks.json")
    plans = sites._read_shared(sites.reconstruction.PLANNING_FILE)
    sources = sites.archive_inputs()
    reviewed = json.loads(sites.REVIEWED.read_text())
    return {key: sites.site_evidence(entities[key], registers, crosschecks, plans, sources, reviewed, day)
            for key in targets if key in entities}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("osm", "buildings", "walk", "underground", "stations", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--cadastre", action="append", required=True, type=Path)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--boundaries", required=True, type=Path)
    args = parser.parse_args()
    if sites.shared_data.status()["status"] not in {"ready", "primary"}:
        raise RuntimeError("공용 원본 연결이 준비되지 않았어요.")
    platforms = read_snapshot(PATH)["records"]
    previous = read_snapshot(EXIT_PATH)
    # Keep the original review cohort fixed on retries after publishing results.
    targets = previous.get("review", {}).get("keys")
    if targets is None:
        targets = [key for key, row in platforms.items()
                   if row["status"] in UNRESOLVED and key not in previous["records"]]
    if len(set(targets)) != len(targets):
        raise ValueError("Duplicate complex in review cohort")
    osm = json.loads(args.osm.read_text())
    boundaries = mapped_boundaries(args.boundaries)
    buildings = json.loads(args.buildings.read_text())
    project = projector("EPSG:4326", sites.TO_METRES)
    stations = json.loads(args.stations.read_text())
    station_coordinates = {tuple(coords) for _, coords, _ in stations}
    if len(station_coordinates) < 1000:
        raise ValueError("Station inventory is incomplete")
    station_index = STRtree([Point(*project(*coords)) for _, coords, _ in stations])
    station_names = [station_name(name or "") for _, _, name in stations]
    index, exit_sources = exit_index(osm, buildings, args.walk, args.underground, station_index, station_names)
    lookup_station = kakao_station_distances.cached_station_lookup()

    entities = catalogue()
    inputs = work_inputs(targets, entities, args.as_of)
    # A map outline may only be assigned to one catalogue identity. Check the
    # full catalogue too, so aliases shared by neighboring complexes cannot
    # cause one public outline to be reused for two properties.
    ownership_inputs = work_inputs(sorted(key for key in entities if key), entities, args.as_of)
    wanted = {pnu for pnus, proof in ownership_inputs.values()
              for pnu in [*pnus, *((proof or {}).get("parcels") or {})]}
    raw = sites.cadastral_parcels(args.cadastre, wanted)
    parcels = {pnu: (sites.projected(row["geometry"], row["crs"]), row["asOf"]) for pnu, row in raw.items()}

    boundary_owners = Counter()
    for key, (pnus, proof) in ownership_inputs.items():
        site, scope = sites.choose_site(pnus, proof, parcels)
        if site is None or scope["scope"] != "representative_parcel":
            continue
        candidate = mapped_site(site, entities[key], boundaries)
        if candidate:
            boundary_owners[candidate[2]] += 1

    results = previous["records"].copy()
    counts = Counter()
    audit_rows = []
    for key in sorted(targets):
        pnus, proof = inputs.get(key, ([], None))
        site, scope = sites.choose_site(pnus, proof, parcels)
        row = {"exitAsOf": osm["asOf"]}
        site_distance = None
        if site is None:
            row["status"] = "site_missing"
        else:
            inferred = mapped_site(site, entities[key], boundaries) if scope["scope"] == "representative_parcel" else None
            if inferred and boundary_owners[inferred[2]] != 1:
                inferred = None
            if inferred:
                site, boundary_url, _ = inferred
                scope = {**scope, "scope": "mapped_site"}
                row["boundaryUrl"] = boundary_url
            row.update({"scope": scope["scope"], "cadastreAsOf": scope["cadastreAsOf"],
                        "siteAreaSqm": round(site.area, 1)})
            value = measure(site, index, exit_sources)
            if value:
                row.update(value)
            elif scope["scope"] == "representative_parcel":
                row["status"] = "whole_site_missing"
            else:
                cached = lookup_station(entities[key]) or {}
                x, y = cached.get("nearestStationLongitude"), cached.get("nearestStationLatitude")
                site_distance = site.distance(station_index.geometries[station_index.nearest(site)])
                if x is not None and y is not None:
                    site_distance = min(site_distance, site.distance(Point(*project(x, y))))
                if site_distance >= STATION_REVIEW_METERS:
                    row.update(status="estimated_no_overlap", percent=0, overHalf=False, overlapSqm=0,
                               atLeastHalf=False, sourceUrls=[OSM_SOURCE, WALK_SOURCE, UNDERGROUND_SOURCE])
                else:
                    row["status"] = "exit_coverage_unverified"
        old = previous["records"].get(key)
        if old and exit_result_quality(old) >= exit_result_quality(row):
            row = old
        results[key] = row
        counts[row["status"] + ("_" + row["scope"] if row["status"] in {"measured_exit", "estimated_no_overlap"} else "")] += 1
        identity = entities.get(key, {})
        audit_rows.append([identity.get(f, "") for f in ("apartmentId", "name", "province", "district", "legalDong", "jibun")]
                          + [row["status"], row.get("scope"), row.get("percent"), row.get("overHalf"),
                             round(site_distance, 1) if site_distance is not None else None])
    if sum(counts.values()) != len(targets):
        raise ValueError("Review outcomes do not match the target count")
    snapshot = {**previous, "records": results,
                "review": {"keys": sorted(targets), "asOf": args.as_of.isoformat(),
                           "counts": dict(counts), "exitPointCount": len(index.geometries),
                           "mappedStationCount": len(station_coordinates)}}
    data = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    temp = args.output.with_suffix(".tmp")
    temp.write_bytes(gzip.compress(data, mtime=0))
    temp.replace(args.output)
    with args.audit.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["단지 고유번호", "단지명", "시도", "시군구", "법정동", "지번", "판정", "대지 범위",
                         "출구 250m 겹침 비율(%)", "절반 초과", "역과 대지 최단거리(m)"])
        labels = {"measured_exit": "양의 겹침 확인", "estimated_no_overlap": "확보 자료로 0% 추정",
                  "whole_site_missing": "전체 대지 경계 미확인", "site_missing": "대지 도면 미확인",
                  "exit_coverage_unverified": "주변 출구 누락 여부 미확인"}
        for row in audit_rows:
            row[6] = labels[row[6]]
            row[7] = {"whole_site": "전체 대지", "representative_parcel": "대표 필지", "mapped_site": "공개 지도 단지 외곽"}.get(row[7], "")
            row[9] = {True: "예", False: "아니요"}.get(row[9], "")
            writer.writerow(row)
    print(len(targets), dict(counts), len(index.geometries), len(station_coordinates), flush=True)


if __name__ == "__main__":
    main()
