"""Build a point-based overlay index from four Seoul Open Data SHP archives."""

import argparse
from collections import defaultdict
import gzip
import io
import json
from pathlib import Path
import re
from zipfile import ZipFile

from pyproj import CRS, Transformer
from shapely import make_valid, STRtree
from shapely.geometry import Point, shape


LAYERS = {"height": 21128, "landscape": 21127, "districtPlan": 21161, "specialPlan": 21164}
TARGET_ZONE = "제3종일반주거지역"
ZONE_DATE = re.compile(r"\(\d{4}-\d{2}-\d{2}\)$")


def read_layer(path):
    import shapefile

    with ZipFile(path) as archive:
        def part(extension):
            return archive.read(next(name for name in archive.namelist() if name.endswith(extension)))

        projection = CRS.from_wkt(part(".prj").decode("ascii"))
        reader = shapefile.Reader(shp=io.BytesIO(part(".shp")), dbf=io.BytesIO(part(".dbf")), encoding="cp949")
        geometries, attributes = [], []
        for feature in reader.iterShapeRecords():
            geometry = make_valid(shape(feature.shape.__geo_interface__))
            if not geometry.is_empty:
                geometries.append(geometry)
                attributes.append([feature.record["DGM_NM"].strip(), feature.record["NTFC_SN"].strip()])
    if not geometries:
        raise ValueError(f"Empty Seoul boundary layer: {path}")
    return Transformer.from_crs("EPSG:4326", projection, always_xy=True), STRtree(geometries), attributes


def normalized_address(value):
    return re.sub(r"\s+", "", str(value or "").removesuffix("번지")).replace("서울특별시", "서울")


def coordinate_index(station_cache):
    by_address = defaultdict(set)
    for table in ("records", "geocodes"):
        for row in station_cache[table].values():
            latitude, longitude = row.get("latitude"), row.get("longitude")
            if (isinstance(latitude, (float, int)) and isinstance(longitude, (float, int))
                    and 37.40 < latitude < 37.72 and 126.72 < longitude < 127.20 and row.get("address")):
                by_address[normalized_address(row["address"])].add((longitude, latitude))
    return {key: next(iter(values)) for key, values in by_address.items() if len(values) == 1}


def build(zoning, station_cache, planning_cache, archives):
    points = coordinate_index(station_cache)
    layers = {key: read_layer(archives / f"{dataset}.zip") for key, dataset in LAYERS.items()}
    records = {}
    for identity, pnu, zones, source, _ in zoning:
        active_zones = sorted({ZONE_DATE.sub("", zone) for zone in zones if "(입안" not in zone})
        if identity["province"] != "서울특별시" or TARGET_ZONE not in active_zones:
            continue
        apartment_id = identity["apartmentId"]
        key = apartment_id or "|".join(identity[field] for field in ("district", "legalDong", "jibun", "name"))
        if key in records:
            raise ValueError(f"Duplicate apartment ID: {apartment_id}")
        address = " ".join(identity[key] for key in ("province", "district", "legalDong", "jibun"))
        point = points.get(normalized_address(address))
        record = {"identity": identity, "pnu": pnu, "zones": active_zones, "parcelSource": source,
                  "pointMatched": bool(point), "originalCohort": TARGET_ZONE in zones}
        if point:
            for layer, (projection, tree, attributes) in layers.items():
                location = Point(*projection.transform(*point))
                matches = sorted({tuple(attributes[i]) for i in tree.query(location, predicate="intersects")})
                if matches:
                    record[layer] = matches
        cached = planning_cache.get(apartment_id, {}).get("parcelReference") or {}
        if cached.get("pnu") == pnu and cached.get("districtPlans"):
            record["parcelPlans"] = cached["districtPlans"]
        records[key] = record
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--zoning", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with gzip.open(args.zoning, "rt") as stream:
        zoning = json.load(stream)
    stations = json.loads((args.cache / "apartment_station_distances.json").read_text())
    planning = json.loads((args.cache / "reconstruction_planning_records.json").read_text())["records"]
    records = build(zoning, stations, planning, args.archives)
    data = {"version": "seoul-reconstruction-far-v1", "boundaryAsOf": "2026-09", "records": records}
    args.output.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
    print(len(records), {field: sum(bool(row.get(field)) for row in records.values())
                         for field in ("pointMatched", *LAYERS, "parcelPlans")})


if __name__ == "__main__":
    main()
