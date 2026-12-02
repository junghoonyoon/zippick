"""Build a local catalogue-wide planning snapshot from official GIS archives."""

import argparse
from collections import Counter
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import struct
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import map_zone_policy
import redevelopment_planning as planning
import redevelopment_planning_import as importer

CADASTRE_SOURCE = "https://www.data.go.kr/data/257550/linkedData.do"
PLAN_SOURCE = "https://www.eum.go.kr/web/op/sv/svItemDet.jsp?dataCd=005&dataTypeCd=SHP"
GYEONGGI_SOURCE = "https://map.gg.go.kr/map/main/grisMapView.do"
PLAN_LAYERS = {
    "KLIP_C_UQ161": ("district_unit_plan", "present_sn"),
    "KLIP_C_UQ165": ("special_planning_zone", "restrict_n"),
}


def source_day(label):
    token = re.search(r"(20\d{6})", label)
    if not token:
        raise ValueError(f"{label}: source date required")
    return dt.datetime.strptime(token[1], "%Y%m%d").date().isoformat()


def records_for_parcels(stream, wanted):
    header = stream.read(32)
    count, header_size, record_size = struct.unpack_from("<IHH", header, 4)
    columns = stream.read(header_size - 32)
    offset = 1
    for field_offset in range(0, header_size - 33, 32):
        field = columns[field_offset:field_offset + 32]
        width = field[16]
        if field[:11].split(b"\x00", 1)[0].upper() in (b"A1", b"PNU") and width == 19:
            break
        offset += width
    else:
        raise ValueError("cadastral PNU field missing")
    for start in range(0, count, 16000):
        length = min(16000, count - start)
        chunk = stream.read(length * record_size)
        if len(chunk) != length * record_size:
            raise ValueError("truncated cadastral DBF")
        for row in range(length):
            base = row * record_size
            if chunk[base] == 42:
                continue
            pnu = chunk[base + offset:base + offset + 19]
            if pnu in wanted:
                yield start + row, pnu.decode("ascii")


def cadastral_parcels(archives, pnus):
    import shapefile
    from pyproj import CRS

    wanted = {pnu.encode("ascii") for pnu in pnus}
    parcels = {}
    duplicates = set()
    with TemporaryDirectory(prefix="zippick-cadastre-") as scratch:
        for archive_path in archives:
            day = source_day(archive_path.name)
            with ZipFile(archive_path) as archive:
                for dbf in (name for name in archive.namelist() if name.lower().endswith(".dbf")):
                    stem = dbf[:-4]
                    member = Path(stem).name
                    with archive.open(dbf) as stream:
                        picked = list(records_for_parcels(stream, wanted))
                    if not picked:
                        continue
                    crs = CRS.from_wkt(archive.read(stem + ".prj").decode("utf-8-sig")).to_string()
                    path = Path(scratch) / member
                    for ext in (".shp", ".shx"):
                        with archive.open(stem + ext) as src, path.with_suffix(ext).open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                    with shapefile.Reader(shp=str(path.with_suffix(".shp")), shx=str(path.with_suffix(".shx"))) as reader:
                        for position, pnu in picked:
                            value = reader.shape(position).__geo_interface__
                            try:
                                importer.geometry(value, crs)
                            except (TypeError, ValueError):
                                continue
                            if pnu in parcels and parcels[pnu]["geometry"] != value:
                                duplicates.add(pnu)
                            parcels[pnu] = {
                                "pnu": pnu, "geometry": value, "crs": crs, "asOf": day,
                                "sourceMember": member, "sourceRecord": position,
                            }
                    path.with_suffix(".shp").unlink()
                    path.with_suffix(".shx").unlink()
    for pnu in duplicates:
        parcels.pop(pnu)
    return parcels


def plan_areas(archive_path, province_codes, excluded_features):
    """Unreviewed spatial features may locate candidate areas, never establish legal rules."""
    import shapefile
    from pyproj import CRS

    areas = []
    rejected = Counter()
    loaded = set()
    seen = set()
    with ZipFile(archive_path) as outer:
        for member in outer.namelist():
            region = re.search(r"_(\d{2})000\.zip$", member)
            if not region or region[1] not in province_codes:
                continue
            day = source_day(member)
            with ZipFile(io.BytesIO(outer.read(member))) as inner:
                for stem, (area_type, id_field) in PLAN_LAYERS.items():
                    if stem + ".shp" not in inner.namelist():
                        continue
                    crs = CRS.from_wkt(inner.read(stem + ".prj").decode("utf-8-sig")).to_string()
                    with shapefile.Reader(**{ext: io.BytesIO(inner.read(stem + "." + ext))
                                              for ext in ("shp", "shx", "dbf")},
                                          encoding="cp949", encodingErrors="replace") as reader:
                        loaded.add((region[1], area_type))
                        for feature in reader.iterShapeRecords():
                            props = feature.record.as_dict()
                            fid = str(props.get(id_field) or "").strip()
                            if fid and fid in excluded_features:
                                continue
                            legacy_id = str(props.get("mnum") or "").strip()
                            area_id = fid or legacy_id or f"{region[1]}:{stem}:{feature.record.oid}"
                            if area_id in seen:
                                area_id = f"{area_id}:{region[1]}:{stem}:{feature.record.oid}"
                            value = feature.shape.__geo_interface__
                            try:
                                importer.geometry(value, crs)
                            except (TypeError, ValueError):
                                rejected["invalid_area_geometry"] += 1
                                continue
                            seen.add(area_id)
                            areas.append({
                                "id": area_id, "sourceFeatureId": fid or legacy_id or None, "sourceLayer": stem,
                                "sourceRecord": feature.record.oid,
                                "name": props.get("alias") or props.get("dgm_nm") or area_type,
                                "jurisdictionCode": props.get("sgg_cd") or region[1],
                                "type": area_type, "status": "unknown", "geometry": value, "crs": crs,
                                "geometrySourceUrl": PLAN_SOURCE, "geometryAsOf": day,
                            })
    return areas, sorted(loaded), dict(rejected)


def catalogue_inputs(entities, reviewed, parcels, pnu_by_id):
    complexes = list(reviewed)
    existing = {row["apartmentId"]: row for row in reviewed}
    audit = {}
    for item in entities:
        identity = planning.identity(item)
        cid = identity["apartmentId"]
        if not cid or not all(identity.values()) or item.get("sectionIdentity"):
            # Keep validation failures out of the rule-bearing snapshot.
            audit[cid or f"unidentified:{len(audit)}"] = {"state": "identity_unresolved", "identity": identity}
            continue
        if cid in existing:
            pnus = [parcel["pnu"] for parcel in existing[cid].get("parcels", []) if parcel.get("pnu")]
            audit[cid] = {"state": "reviewed", "identity": identity, "pnus": pnus}
            continue
        pnu = pnu_by_id.get(cid)
        parcel = parcels.get(pnu)
        state = "parcel_boundary_missing" if pnu else "parcel_identity_missing"
        if parcel:
            state = "representative_parcel"
            complexes.append({
                "id": cid, **identity, "matchMethod": "parcel_union",
                "boundaryAsOf": parcel["asOf"], "boundarySourceUrl": CADASTRE_SOURCE, "parcels": [parcel],
                "reviewReason": "whole_site_or_applicable_plan_unverified",
            })
        audit[cid] = {"state": state, "identity": identity, "pnu": pnu}
    return complexes, audit


def maintenance_areas(path, *, gyeonggi=False):
    """Import municipal reference polygons for review only."""
    source = json.loads(path.read_text(encoding="utf-8"))
    areas = []
    for feature in source["ggBoundaries" if gyeonggi else "features"]:
        row = feature["properties"]
        if gyeonggi:
            if map_zone_policy.GG_KINDS.get((row["sourceLayer"], row.get("USE_CD"))) != "renewal":
                continue
            area_id = f"gg-zone:{row['sourceLayer']}:{row['OBJECTID']}"
            name = (row.get("ALIAS") or "").strip() or (row.get("REMARK") or "").strip() or "정비구역"
            district = row["STD_SGGCD"]
            url, day = GYEONGGI_SOURCE, source["checkedAt"]
        else:
            if row.get("projectType") not in map_zone_policy.RENEWAL_TYPES:
                continue
            area_id = f"seoul-project:{row['id']}"
            name, district = row["name"], row["districtCode"]
            url, day = source["sourceUrl"], source["sourceDate"]
        areas.append({"id": area_id, "name": name, "jurisdictionCode": district,
                      "type": "maintenance_zone", "status": "unknown", "geometry": feature["geometry"],
                      "crs": "EPSG:4326", "geometrySourceUrl": url, "geometryAsOf": day})
    return areas


def candidate_pnus(entities, day):
    from apartment_reconstruction import parcel
    from building_register_identity import pnu_variants
    from renewal_regulatory_assessment import _register_parcel_link

    pnus = {}
    for row in entities:
        if not row.get("apartmentId"):
            continue
        registered = _register_parcel_link(row, day)
        variants = pnu_variants(row, parcel(row), day=day)
        pnus[str(row["apartmentId"])] = registered.get("pnu") or (variants[-1] if variants else "")
    return pnus


def build(entities, manifest, *, cadastre, plans, maintenance=None, gyeonggi_maintenance=None):
    day = planning.date(manifest["asOf"])
    pnu_by_id = candidate_pnus(entities, day)
    provinces = {pnu[:2] for pnu in pnu_by_id.values() if pnu}
    parcels = cadastral_parcels(cadastre, {pnu for pnu in pnu_by_id.values() if pnu})
    complexes, audit = catalogue_inputs(entities, manifest["complexes"], parcels, pnu_by_id)
    curated = manifest["areas"]
    areas, loaded, rejected = plan_areas(plans, provinces, {zone.get("sourceFeatureId") for zone in curated})
    maintenance_sources = {}
    for path, region in ((maintenance, "seoul"), (gyeonggi_maintenance, "gyeonggi")):
        if not path:
            continue
        rows = maintenance_areas(path, gyeonggi=region == "gyeonggi")
        valid = []
        for row in rows:
            try:
                importer.geometry(row["geometry"], row["crs"])
            except (TypeError, ValueError):
                continue
            valid.append(row)
        areas.extend(valid)
        maintenance_sources[region] = {"features": len(valid), "rejectedGeometries": len(rows) - len(valid)}
    # Curated matches are decided without unreviewed layers entering their scope checks.
    snapshot = importer.compile_snapshot(manifest)
    reviewed = snapshot["complexPlanningMatches"]
    reviewed_only = {row["apartmentId"] for row in manifest["complexes"]}
    new = [row for row in complexes if row["apartmentId"] not in reviewed_only]
    batch_input = {**manifest, "areas": [*curated, *areas], "complexes": new or manifest["complexes"]}
    candidate = importer.compile_snapshot(batch_input)
    candidate["complexPlanningMatches"].update(reviewed)
    for cid, info in audit.items():
        row = candidate["complexPlanningMatches"].get(cid)
        if row is None and all(info["identity"].values()) and info["state"] != "identity_unresolved":
            row = {"identity": info["identity"], "matches": [], "status": "needs_review",
                   "reviewReason": info["state"]}
            candidate["complexPlanningMatches"][cid] = row
        info["matches"] = [match["areaId"] for match in (row or {}).get("matches", [])]
        if row and info["state"] == "representative_parcel" and info["matches"]:
            info["state"] = "plan_overlap_needs_review"
    for entity in entities:
        cid = planning.identity(entity)["apartmentId"]
        if cid in audit:
            plan = planning.evaluate(entity, None, candidate, day=day)["planning"]
            audit[cid]["verifiedRuleIds"] = [source["ruleId"] for source in plan["sources"]]
    # Include unresolved identities and source coverage in the audit and version.
    candidate["catalogueCoverage"] = {
        "total": len(entities), "statuses": dict(Counter(row["state"] for row in audit.values())),
        "cadastreArchives": [path.name for path in cadastre], "planLayers": loaded,
        "rejectedAreaFeatures": rejected, "maintenanceSources": maintenance_sources,
    }
    versioned = {key: value for key, value in candidate.items() if key != "sourceVersion"}
    candidate["sourceVersion"] = hashlib.sha256(
        json.dumps(versioned, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    planning.validate_snapshot(candidate)
    return candidate, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--supplement", type=Path, action="append", default=[])
    parser.add_argument("--cadastre", type=Path, action="append", required=True)
    parser.add_argument("--plans", type=Path, required=True)
    parser.add_argument("--maintenance", type=Path)
    parser.add_argument("--gyeonggi-maintenance", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    from real_estate_search import APARTMENT_MASTER

    inputs = [args.manifest, *args.supplement, *args.cadastre, args.plans]
    inputs.extend(path for path in (args.maintenance, args.gyeonggi_maintenance) if path)
    if args.output.resolve() == args.audit.resolve() or any(
        path.resolve() in {args.output.resolve(), args.audit.resolve()} for path in inputs
    ):
        parser.error("snapshot and audit must be separate from each other and all source files")
    manifest = importer.load_manifest(args.manifest, args.supplement)
    entities = [row for row in APARTMENT_MASTER if not row.get("aggregate")]
    snapshot, audit = build(entities, manifest, cadastre=args.cadastre, plans=args.plans,
                            maintenance=args.maintenance, gyeonggi_maintenance=args.gyeonggi_maintenance)
    importer.write(args.audit, {"sourceVersion": snapshot["sourceVersion"],
                                "coverage": snapshot["catalogueCoverage"], "complexes": audit})
    affected = importer.install_snapshot(args.output, snapshot)
    print(json.dumps({**snapshot["catalogueCoverage"], "affectedComplexes": affected,
                      "output": str(args.output), "audit": str(args.audit)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
