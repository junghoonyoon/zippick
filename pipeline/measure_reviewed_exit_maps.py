"""Measure screened boundaries locally. Publish only explicitly reviewed identities."""

import argparse
import csv
import fcntl
import gzip
import json
from collections import Counter
from datetime import date
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

import build_exit_site_overlap as ex
from review_exit_maps import MODEL, candidates
from shapely import Point, STRtree


def exit_buffers(root):
    def read(filename):
        return json.loads((root / filename).read_text())

    osm = read("exits.json")
    stations = read("osm-stations.json")
    project = ex.projector("EPSG:4326", ex.sites.TO_METRES)
    points = STRtree([Point(*project(*coords)) for _, coords, _ in stations])
    names = [ex.station_name(name or "") for _, _, name in stations]
    index, sources = ex.exit_index(
        osm,
        read("exit-building-supplement.json"),
        root / "seoul-walk.csv",
        root / "seoul-underground-21213.csv",
        points,
        names,
    )
    return index, sources, osm["asOf"]


def assess(case, result, review):
    if not review:
        return "AI 판독 전"
    if (
        review["key"] != case["key"]
        or review["model"] != MODEL
        or review["digest"] != case["digest"]
    ):
        return "입력 자료 불일치"
    verdict = review["verdict"]
    if verdict["decision"] != "accept":
        return "AI 판독 보류"
    if str(verdict.get("exit")) != case["pin"]:
        return "출구 번호 불일치"
    site, parcel = case["site"], case["parcel"]
    if ex.apartment_identity.phase_conflicts(case["name"], case["feature"]["name"]):
        return "차수 불일치"
    if len(site.geoms if site.geom_type == "MultiPolygon" else [site]) > 1:
        return "외곽선 분리"
    if site.intersection(parcel).area < 0.9 * parcel.area:
        return "대표 지번 일부 누락"
    if any(g.intersection(site).area < 0.95 * g.area for g in case["blocks"]):
        return "건물이 경계를 벗어남"
    if not result:
        return "출구 누락 여부 확인 필요"
    if 45 <= result["percent"] <= 55:
        return "절반 부근 재검토"
    return "검토 후보"


def publish(updates):
    path = ex.EXIT_PATH
    with path.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        original = stream.read()
        snapshot = json.loads(gzip.decompress(original))
        records = snapshot["records"]
        for key, new in updates.items():
            if (
                records[key]["status"] != "whole_site_missing"
                or key not in snapshot["review"]["keys"]
            ):
                raise ValueError("기존 측정값 또는 검토 대상 변경")
            records[key] = new
        counts = Counter()
        for key in snapshot["review"]["keys"]:
            r = records[key]
            suffix = (
                "_" + r["scope"]
                if r["status"] in {"estimated_no_overlap", "measured_exit"}
                else ""
            )
            counts[r["status"] + suffix] += 1
        snapshot["review"]["counts"] = dict(counts)
        payload = json.dumps(
            snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream_out:
            tmp = Path(stream_out.name)
            stream_out.write(gzip.compress(payload, mtime=0))
        try:
            if ex.read_snapshot(tmp) != snapshot or path.read_bytes() != original:
                raise RuntimeError("측정 자료 동시 변경 또는 검증 오류")
            tmp.chmod(path.stat().st_mode & 0o777)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def process(root, limit, approved):
    index, sources, day = exit_buffers(root)
    counts = Counter()
    updates = {}
    rows = []
    for i, c in enumerate(islice(candidates(root), limit), 1):
        site = c["site"]
        feature = c["feature"]
        key = c["key"]
        identity = key.split("\x1f")
        path = root / "map-decisions" / (c["digest"] + ".json")
        review = json.loads(path.read_text()) if path.exists() else None
        measurement = ex.measure(site, index, sources)
        status = assess(c, measurement, review)
        counts[status] += 1
        url = f"https://www.openstreetmap.org/{feature['kind']}/{feature['osmId']}"
        rows.append(
            [
                i,
                identity[1],
                c["name"],
                " ".join(identity[2:]),
                feature["name"],
                c["pin"],
                round(c["near"][0][0], 1),
                len(c["blocks"]),
                status,
                measurement["percent"] if measurement else "",
                url,
            ]
        )
        if identity[1] in approved and status == "검토 후보":
            updates[key] = dict(
                measurement,
                scope="mapped_site",
                siteAreaSqm=round(site.area, 1),
                exitAsOf=day,
                boundaryMethod="ai_reviewed_map",
                boundaryUrl=url,
                boundaryCheckedAt=date.today().isoformat(),
                reviewModel=review["model"],
                reviewDigest=c["digest"],
            )
    with (root / "exit-map-review.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        w = csv.writer(f)
        w.writerow(
            [
                "순서",
                "단지번호",
                "단지명",
                "주소",
                "공개 지도 명칭",
                "가까운 번호 출구",
                "외곽에서 번호 출구까지(m)",
                "주택 건물 도형 수",
                "상태",
                "후보 외곽 기준 포함률(%, 미확정)",
                "공개 지도",
            ]
        )
        w.writerows(rows)
    print(len(rows), counts, "positive", sum(r[-2] != "" for r in rows))
    if approved:
        if len(updates) != len(approved):
            raise ValueError("승인 목록과 검토 후보 불일치")
        publish(updates)
        print("published", len(updates))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--publish", nargs="+", default=[])
    args = parser.parse_args()
    process(args.root, args.limit, set(args.publish))
