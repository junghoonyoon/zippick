"""One catalogue for search and sales. Never infer a new lot from a name.

The small register overlay is keyed by REB id and the old parcel. A second
file contains exact MOLIT listings without a usable register entry. These get
a local, address-specific id, never another building's register number.
"""
import csv
import datetime
from pathlib import Path

import apartment_identity as identity
import apartment_sections

DATA = Path(__file__).resolve().parents[1] / "data"
REGISTER = DATA / "leader_register_links.csv"
PROJECTS = DATA / "leader_project_links.csv"
SUPPLEMENT = DATA / "분양권_입주예정_아파트_보강.csv"


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def location(row):
    return (row.get("시도"), row.get("자치구") or row.get("시군구"),
            row.get("법정동") or row.get("읍면동"), row.get("지번"))


def _join(*values):
    return "|".join(dict.fromkeys(v for v in values if v))


def _verified(row):
    # The ordinary public-brand filter still applies to every other row.
    return {**row, "verifiedSale": True,
            "별칭": _join(row.get("별칭"), row.get("거래명"))}


def _updated(row, current):
    # Keep the id and the original name used by scores/links. Adopt a new
    # parcel only when the two dated registers agree on the original site.
    if not current:
        return row
    old = location(row)
    new = location(current)
    dong = old[2]
    if dong and dong.endswith(("면", "읍")) and old[3]:
        dong = old[3].split()[0]
    if (old[:2] != new[:2] or current["이전지번"] != old[3]
            or new[2].split()[-1] not in {dong, old[2]}
            or row.get("세대수") != current.get("세대수")):
        return row
    result = {**row, "거래명": current["거래명"], "출처": current["출처"]}
    if current["지번"] != old[3]:
        for field in ("지번", "주소", "필지고유번호"):
            result[field] = current[field]
    return _verified(result)


def _key(row, compact):
    province, district, dong, lot = location(row)
    if not dong or not lot:
        return None
    # One feed records 읍/면 and 리 in separate fields, another in one.
    if dong.endswith(("읍", "면")) and " " in lot and lot.split()[0].endswith("리"):
        village, lot = lot.split(maxsplit=1)
        dong += " " + village
    return (province, district, dong, identity.parcel_key(lot), compact(row["대표단지명"]))


def catalogue_rows(paths, compact):
    """Stream register, reviewed projects and the presale supplement once."""
    if SUPPLEMENT not in paths:
        for path in paths:
            if path.exists():
                for original in read_rows(path):
                    yield from apartment_sections.source_rows(original)
        return
    register = list(read_rows(REGISTER))
    updates = {row["단지고유번호"]: row for row in register if row["이전지번"]}
    additions = [_verified(row) for row in register if not row["이전지번"]]
    projects = list(read_rows(PROJECTS))
    # Administrative dong/lot spellings are replaced only by explicit,
    # reviewed source keys. Unknown or conflicting ids are not overridden.
    overrides = {(r["법정동코드"], r["원본동"], r["원본지번"], compact(r["원본명"])): r
                 for r in projects if r["원본명"]}
    existing = set()
    for path in paths:
        if not path.exists():
            continue
        if path == SUPPLEMENT:
            for row in additions:
                existing.add(_key(row, compact))
                yield row
            for row in projects:
                if not row["원본명"]:
                    yield row
        for original in read_rows(path):
            for row in apartment_sections.source_rows(original):
                code = row.get("단지고유번호") or row.get("apartmentId")
                if code:
                    row = _updated(row, updates.get(code))
                    existing.add(_key(row, compact))
                elif path == SUPPLEMENT:
                    replacement = overrides.get((row.get("법정동코드"), row.get("법정동"),
                                                 row.get("지번"), compact(row.get("대표단지명"))))
                    if replacement:
                        # The raw supplement can contain a sibling's alias and
                        # planned date. Keep only reviewed names on replacement.
                        row = {**row, **replacement,
                               "입주예정월": row.get("입주예정월") if replacement["상태"] == "분양권" else "",
                               "별칭": _join(row.get("대표단지명"), replacement["거래명"])}
                    key = _key(row, compact)
                    if key and key in existing:
                        continue
                yield row


def attach_reviewed_points(catalogue):
    """Share a verified Seoul map pin with search and rankings, never a station estimate."""
    import living_area_context as context

    path = context.POINTS_PATH
    today = datetime.date.today()
    if not path.is_file() or not context.sources.allowed("seoul-apartment-points", day=today):
        return
    try:
        modified = path.stat().st_mtime_ns
        if not context.recent(context._read(str(path), modified).get("checkedAt"), today):
            return
        points, _ = context._verified_points(str(path), modified)
    except (OSError, ValueError, KeyError, TypeError):
        return
    for source in (REGISTER, PROJECTS):
        for row in read_rows(source):
            code = row.get("kaptCode")
            entity = catalogue.get(row["단지고유번호"])
            point = points.get(code)
            if (not code or not entity or not point or entity.get("kaptCode") != code
                    or entity.get("latitude") or entity.get("longitude")
                    or entity.get("province") != "서울특별시"
                    or entity.get("district") != point.get("sgg_addr")
                    or entity.get("legalDong") != point.get("emd_addr")
                    or identity.entity_parcel(entity) != identity.parcel_key(row["지번"])):
                continue
            try:
                lat, lon = float(point["ycrd"]), float(point["xcrd"])
            except (ValueError, KeyError, TypeError):
                continue
            if 33 <= lat <= 39 and 124 <= lon <= 132:
                entity.update(latitude=lat, longitude=lon, coordinateBasis="official_point")
