"""Local, approximate reference only. Do not infer a zero from unavailable exit data."""

import argparse, csv, json
from pathlib import Path
from collections import Counter
from datetime import date
import shapely as s
from verify_exit_lots import compact
from measure_reviewed_exit_maps import exit_buffers, ex, publish

LULC = "https://registry.opendata.aws/io-lulc/"


def outline(p, blocks, lots):
    b = s.union_all(blocks)
    selected = [p]
    if b.difference(p).area > 0.02 * b.area:
        for g in lots:
            if g.intersection(p).area > 1:
                continue
            cross = b.intersection(g).area
            if cross >= max(4, g.area * 0.10):
                selected.append(g)
    site = s.union_all(selected)
    if (
        site.geom_type != "Polygon"
        or not site.is_valid
        or len(selected) > 10
        or site.area > 12 * p.area
    ):
        return None
    if any(site.intersection(x).area < 0.95 * x.area for x in blocks):
        return None
    if not 0.03 <= b.area / site.area <= 1.02:
        return None
    return site


def satellite(root, points):
    import rasterio
    from rasterio.windows import Window
    from pyproj import Transformer

    path = root / "52S_2024.tif"
    if path.stat().st_size != 115876820:
        raise ValueError("위성영상 크기 불일치")
    with rasterio.open(path) as src:
        pr = Transformer.from_crs(ex.sites.TO_METRES, src.crs, always_xy=True)
        result = {}
        for k, g in points.items():
            p = g.representative_point()
            i, j = src.index(*pr.transform(p.x, p.y))
            if i < 1 or j < 1 or i >= src.height - 1 or j >= src.width - 1:
                continue
            a = src.read(1, window=Window(j - 1, i - 1, 3, 3))
            result[k] = int((a == 7).sum())
        return result


def coverage(site, idx, src, stations, numbered, station):
    m = ex.measure(site, idx, src)
    if m:
        if 45 <= m["percent"] <= 55:
            return None, "절반 부근"
        for radius in (245, 255):
            circles = [
                idx.geometries[i].centroid.buffer(radius, quad_segs=96)
                for i in idx.query(site, predicate="dwithin", distance=6)
            ]
            if (site.intersection(s.union_all(circles)).area > site.area / 2) != m[
                "overHalf"
            ]:
                return dict(m, thresholdSensitive=True), "거리 오차에 민감"
        return m, "등록 출구 겹침"
    if station is None or not len(numbered.geometries) or not len(idx.geometries):
        return None, "역 위치 부족"
    nearby = [station] + [
        stations.geometries[i]
        for i in stations.query(site, predicate="dwithin", distance=750)
    ]
    closest = numbered.geometries[numbered.nearest(site)].distance(site)
    if closest < 270 or len(idx.query(site, predicate="dwithin", distance=20)):
        return None, "출구 반경 경계 인접"
    if min(site.distance(pt) for pt in nearby) < 750:
        for pt in nearby:
            if site.distance(pt) > 750:
                continue
            pins = numbered.query(pt, predicate="dwithin", distance=350)
            if len(pins) < 2 or site.distance(pt) < 300:
                return None, "주변 출구 추가 확인"
    return dict(
        closestNumberedExitM=round(closest,1),
        nearestStationM=round(min(site.distance(pt) for pt in nearby),1),
        status="estimated_no_overlap",
        percent=0,
        overHalf=False,
        atLeastHalf=False,
        overlapSqm=0,
        sourceUrls=[ex.OSM_SOURCE, ex.WALK_SOURCE, ex.UNDERGROUND_SOURCE],
    ), "등록 출구 기준 0% 추정"


def run(root, save):
    read = lambda name: json.loads((root / (name + ".json")).read_text())
    sites = read("ai-sites")
    keys = read("remaining-8620")
    assert len(keys) == len(set(keys)) == 8620
    previous = ex.read_snapshot(ex.EXIT_PATH)["records"]
    assert all(
        previous[k]["status"] == "whole_site_missing"
        or previous[k].get("boundaryMethod") == "public_lot_estimate"
        for k in keys
    )
    b = read("ai-buildings") | read("control-buildings")
    lots = read("neighbor-lots") | read("more-lots")
    old = {t["key"] for t in read("lot-queue") if "digest" in t and not t["control"]}
    mapped = read("osm-complex-boundaries")
    ranked = {row[1]: row for row in read("ai-ranked")}
    idx, src, day = exit_buffers(root)
    proj = ex.projector("EPSG:4326", ex.sites.TO_METRES)
    stations = s.STRtree([s.Point(*proj(*pt)) for _, pt, _ in read("osm-stations")])
    numbered = s.STRtree(
        [
            s.Point(*proj(*f["geometry"]["coordinates"]))
            for f in read("exits")["features"]
            if f["properties"].get("ref")
        ]
    )
    parcels = {k: s.from_wkb(sites[k]["geom"]) for k in keys}
    aerial = read("aerial")["results"]
    print(
        "aerial matches",
        sum(
            int(
                s.intersects(
                    list(parcels.values()),
                    s.box(*proj(*r["bbox"][:2]), *proj(*r["bbox"][2:])),
                ).sum()
            )
            for r in aerial
        ),
    )
    land = satellite(root, parcels)
    print("satellite", len(land), Counter(land.values()), flush=True)
    rows = []
    updates = {}
    geo = {}
    stats = Counter()
    for k in keys:
        v = sites[k]
        p = parcels[k]
        _, id_, prov, city, dong, j = k.split("\x1f")
        name = v["name"]
        records = b.get(v["pnu"], [])
        blocks = [s.from_wkb(r[-1]) for r in records if r and r[2] == "공동주택"]
        labels = {
            compact(r[0] or r[1]) for r in records if r and r[2] == "공동주택"
        } - {""}
        names = {
            compact(n)
            for n in [name, *(v.get("aliases") or [])]
            if n and not ex.apartment_identity.phase_conflicts(name, n)
        } - {""}
        distance, _, _, _, _, polys, st = ranked[k]
        site = None
        method = ""
        m = None
        url = None
        if v["n"] != 1:
            reason = "대표 지번 공유"
        elif k in old:
            reason = "기존 도면 검수 보류"
        elif land.get(k, 0) < 3:
            reason = "위성영상 건물 지역 확인 부족"
        elif None in records:
            reason = "건물 도형 오류"
        else:
            if len(polys) == 1 and polys[0][2] == 1:
                i, label, _, ratio = polys[0]
                g = ex.sites.projected(mapped[i]["geometry"], "EPSG:4326")
                if (
                    compact(label) in names
                    and not ex.apartment_identity.phase_conflicts(name, label)
                    and 0.83 <= ratio <= 1.35
                    and len(s.get_parts(g)) == 1
                    and g.intersection(p).area >= 0.9 * p.area
                    and all(g.intersection(x).area >= 0.95 * x.area for x in blocks)
                ):
                    site = g
                    method = "지도 외곽"
                    url = f"https://www.openstreetmap.org/{mapped[i]['kind']}/{mapped[i]['osmId']}"
            if site is None:
                if not blocks:
                    reason = "주택 도형 부족"
                elif not names.intersection(labels):
                    reason = "건물명 대조 필요"
                elif polys and (len(polys) > 1 or polys[0][2] > 1):
                    reason = "여러 단지 경계 중복"
                elif polys and not 0.83 <= polys[0][3] <= 1.35:
                    reason = "후보 외곽과 면적 차이"
                else:
                    site = outline(p, blocks, [s.from_wkb(h) for h in lots[k]])
                    reason = "건물과 필지 경계 불일치"
                    method = "건물과 필지"
            if site is not None:
                geo[id_] = site.wkb_hex
                m, reason = coverage(
                    site,
                    idx,
                    src,
                    stations,
                    numbered,
                    s.Point(*proj(*st[:2])) if all(st[:2]) else None,
                )
                if m:
                    value = dict(
                        m,
                        scope="mapped_site",
                        boundaryMethod="public_lot_estimate",
                        boundaryBasis=method,
                        siteAreaSqm=round(site.area, 1),
                        cadastreAsOf="2026-11-08",
                        buildingAsOf="2026-11-09",
                        exitAsOf=day,
                        boundaryCheckedAt=date.today().isoformat(),
                        landCoverSource=LULC,
                        landCoverYear=2024,
                    )
                    if url:
                        value["boundaryUrl"] = url
                    updates[k] = value
        stats[reason] += 1
        rows.append(
            [
                id_,
                name,
                prov,
                city,
                dong,
                j,
                distance,
                land.get(k, ""),
                method if site is not None else "",
                reason,
                m["percent"] if m else "",
                m["overHalf"] if m else "",
            ]
        )
    print(len(geo), len(updates), stats)
    assert len(rows) == len(set(r[0] for r in rows)) == 8620
    (root / "rough-outlines.json").write_text(json.dumps(geo))
    if save:
        new = {
            k: v
            for k, v in updates.items()
            if previous[k]["status"] == "whole_site_missing"
        }
        if new:
            publish(new)
        assert all(
            exval["percent"] == updates[k]["percent"]
            for k, exval in ex.read_snapshot(ex.EXIT_PATH)["records"].items()
            if k in updates
        )
    path = Path("docs/exit-boundary-8620.csv") if save else root / "preview.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(
            [
                "단지번호",
                "단지명",
                "시도",
                "지역",
                "법정동",
                "지번",
                "대표 필지에서 번호 출구까지(m)",
                "시가지 화소 수(9개 중)",
                "외곽 근거",
                "결과",
                "등록 출구 250m 추정(%)",
                "절반 초과",
            ]
        )
        w.writerows(rows)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("root", type=Path)
    a.add_argument("--publish", action="store_true")
    args = a.parse_args()
    run(args.root, args.publish)
