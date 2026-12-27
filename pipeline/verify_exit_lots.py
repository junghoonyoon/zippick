"""Audit model-selected lots against known sites and export approved references."""

import argparse, csv, json, re
from collections import Counter
from datetime import date
from pathlib import Path
import shapely as s
from measure_reviewed_exit_maps import exit_buffers, ex, publish
from review_exit_maps import MODEL


def compact(name):
    return ex.boundary_name(re.sub(r"\([0-9-]+\)$", "", name))


def check(t, ids, idx, src):
    lots = [s.from_wkb(t["lots"][i - 1]) for i in ids]
    b = s.from_wkb(t["building"])
    site = s.union_all(lots)
    if ids != t["expected"]:
        return "AI와 건물 좌표 불일치", None
    if any(p.intersection(b).area < 0.1 * p.area for p in lots):
        return "도로 등 다른 필지 가능성", None
    if compact(t["name"]) not in {compact(v) for v in t["labels"]}:
        return "건물명 재확인", None
    m = ex.measure(site, idx, src)
    if not m:
        return "출구 겹침 미확인", None
    if 45 <= m["percent"] <= 55:
        return "절반 부근", None
    for radius in (245, 255):
        circles = [
            idx.geometries[i].centroid.buffer(radius, quad_segs=96)
            for i in idx.query(site, predicate="dwithin", distance=6)
        ]
        if (site.intersection(s.union_all(circles)).area > site.area / 2) != m[
            "overHalf"
        ]:
            return "거리 변화에 따라 절반 판정 달라짐", None
    return "검토 후보", dict(
        m,
        scope="mapped_site",
        boundaryMethod="ai_building_lots",
        siteAreaSqm=round(site.area, 1),
        exitAsOf=t["day"],
        cadastreAsOf="2026-11-08",
        buildingAsOf="2026-11-09",
        reviewModel=MODEL,
        reviewDigest=t["digest"],
        parcelCount=len(ids),
        boundaryCheckedAt=date.today().isoformat(),
    )


def audit(root, approved):
    idx, src, day = exit_buffers(root)
    data = json.loads((root / "lot-queue.json").read_text())
    snapshot = ex.read_snapshot(ex.EXIT_PATH)["records"]
    controls = []
    rows = []
    updates = {}
    cost = 0
    for t in data:
        k = t["key"]
        _, id_, p, c, d, j = k.split("\x1f")
        state = t["state"]
        m = None
        if "digest" in t:
            answer = json.loads(
                (root / "lot-results" / (t["digest"] + ".json")).read_text()
            )
            assert answer["digest"] == t["digest"] and t["day"] == day
            ids = answer["ids"]
            cost += answer["cost"]
            if t["control"]:
                g = s.union_all([s.from_wkb(t["lots"][i - 1]) for i in ids])
                ref = s.from_wkb(t["base"])
                a = ex.measure(ref, idx, src)["percent"]
                b = (ex.measure(g, idx, src) or {}).get("percent", 0)
                controls.append(
                    [
                        id_,
                        t["name"],
                        round(g.intersection(ref).area / g.union(ref).area * 100, 3),
                        a,
                        b,
                        int((a > 50) == (b > 50)),
                        int(ids == t["expected"]),
                    ]
                )
                continue
            state, m = check(t, ids, idx, src)
            if m:
                print(id_, t["name"], p, c, d, j, m["percent"])
                if id_ in approved:
                    updates[k] = m
                if id_ in approved or snapshot[k].get("reviewDigest") == t["digest"]:
                    state = "로컬 반영"
        if not t["control"]:
            rows.append(
                [
                    id_,
                    t["name"],
                    p,
                    c,
                    d,
                    j,
                    state,
                    m["percent"] if m else "",
                    m["overHalf"] if m else "",
                ]
            )
    print(
        len(rows),
        Counter(r[6] for r in rows),
        len(controls),
        sum(x[2] == 100 for x in controls),
        sum(x[5] for x in controls),
        cost,
    )
    assert len(rows) == 4699 and len(updates) == len(approved)
    if approved:
        publish(updates)
    for name, header, table in [
        (
            "audit",
            [
                "단지번호",
                "단지명",
                "경계 일치 면적 비율(%)",
                "지적도 포함률",
                "AI 포함률",
                "절반 초과 일치",
                "건물 좌표 검사 일치",
            ],
            controls,
        ),
        (
            "results",
            [
                "단지번호",
                "단지명",
                "시도",
                "지역",
                "법정동",
                "지번",
                "상태",
                "출구 250m 포함률(%)",
                "절반 초과",
            ],
            rows,
        ),
    ]:
        with open(
            "docs/exit-lots-" + name + ".csv", "w", encoding="utf-8-sig", newline=""
        ) as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(header)
            w.writerows(table)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("root", type=Path)
    a.add_argument("--publish", nargs="+", default=[])
    args = a.parse_args()
    audit(args.root, set(args.publish))
