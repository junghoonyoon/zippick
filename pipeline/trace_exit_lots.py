"""Reconstruct candidate site polygons from public cadastral and building maps."""

import argparse, io, base64, hashlib, json, random
from collections import Counter
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageDraw
import shapely as s
from exit_parcel_neighbors import cases
from measure_reviewed_exit_maps import exit_buffers, ex
from review_exit_maps import MODEL, client


def draw(lots, b):
    img = Image.new("RGB", (640, 640), "white")
    pen = ImageDraw.Draw(img)
    x, y, X, Y = s.total_bounds([b])
    scale = 352 / max(X - x, Y - y)

    def convert(pt):
        return (
            round(320 + (pt[0] - (x + X) / 2) * scale),
            round(320 - (pt[1] - (y + Y) / 2) * scale),
        )

    def outline(g, color, fill):
        for part in s.get_parts(g):
            pen.polygon(
                [convert(p) for p in part.exterior.coords],
                fill=fill,
                outline=color,
                width=2,
            )
            for ring in part.interiors:
                pen.polygon(
                    [convert(p) for p in ring.coords], fill="white", outline=color
                )

    outline(b, "#1a5090", "#9bccfb")
    for lot in lots:
        outline(lot, "#6f4a2c", None)
    for i, lot in enumerate(lots, 1):
        point = (
            lot.intersection(b).representative_point()
            if lot.intersection(b).area > 1
            else lot.representative_point()
        )
        u, v = convert(point.coords[0])
        pen.text(
            (u, v),
            str(i),
            fill="#b00000",
            font_size=17,
            anchor="mm",
            stroke_width=2,
            stroke_fill="white",
        )
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def build(root):
    def read(name):
        return json.loads((root / (name + ".json")).read_text())

    idx, src, day = exit_buffers(root)
    neighbors = read("neighbor-lots")
    buildings = read("ai-buildings") | read("control-buildings")
    counts = Counter()
    queue = []
    for k, v, control in cases(root):
        rows = buildings.get(v["pnu"], [])
        blocks = [s.from_wkb(r[-1]) for r in rows if r and r[2] == "공동주택"]
        p = s.from_wkb(v["geom"])
        item = dict(key=k, name=v["name"], control=control, day=day)
        queue.append(item)
        if v["n"] != 1:
            item["state"] = "지번 공유"
            continue
        if not blocks or None in rows:
            item["state"] = "주택 도형 부족"
            continue
        b = s.union_all(blocks)
        lots = [s.from_wkb(z) for z in neighbors[k]]
        selected = [
            g for g in lots if g.intersection(b).area >= max(4, min(25, g.area * 0.08))
        ]
        if not selected or len(selected) > 10:
            item["state"] = "필지 식별 불가"
            continue
        site = s.union_all(selected)
        if not control and not ex.measure(site, idx, src):
            item["state"] = "후보 필지와 출구 반경 겹침 미확인"
            continue
        if (
            site.geom_type != "Polygon"
            or site.intersection(p).area < 0.99 * p.area
            or b.intersection(site).area < 0.97 * b.area
            or site.area > max(p.area * 12, 15 * b.area)
        ):
            item["state"] = "필지 연결 또는 면적 불일치"
            continue
        extras = sorted(
            [g for g in lots if g not in selected], key=lambda g: g.distance(b)
        )[:10]
        diagram = selected + extras
        random.Random(k).shuffle(diagram)
        img = draw(diagram, b)
        prompt = '파란 건물은 같은 단지의 공동주택이고 갈색은 지적도 경계, 숫자는 필지 번호다. 건물이 실제로 상당 부분 걸쳐 있는 필지만 선택해 단지 외곽을 만들어라. 단순 접촉, 도로와 빈 땅은 제외한다. 번호를 읽기 어려우면 빈 목록. JSON {"lots":[정수,...]}만 답한다.'
        key = hashlib.sha256(img + (prompt + MODEL + k).encode()).hexdigest()
        (root / "lot-images" / f"{key}.png").write_bytes(img)
        item.update(
            state="검토 대기",
            digest=key,
            prompt=prompt,
            expected=sorted(diagram.index(g) + 1 for g in selected),
            lots=[g.wkb_hex for g in diagram],
            base=p.wkb_hex,
            building=b.wkb_hex,
            labels=list(set(r[0] or r[1] for r in rows if r[2] == "공동주택")),
        )
    for flag in (True, False):
        print(flag, Counter(t["state"] for t in queue if t["control"] == flag))
    (root / "lot-queue.json").write_text(json.dumps(queue, ensure_ascii=False))


def run(root, limit):
    queue = json.loads((root / "lot-queue.json").read_text())
    assert (
        client.config.OPENROUTER_BASE_URL.rstrip("/") == "https://openrouter.ai/api/v1"
    )

    def one(t):
        f = root / "lot-results" / (t["digest"] + ".json")
        if f.exists():
            return
        image = base64.b64encode(
            (root / "lot-images" / (t["digest"] + ".png")).read_bytes()
        ).decode()
        r = client.chat(
            "exit_lot_trace",
            model=MODEL,
            reasoning={"effort": "low"},
            max_tokens=1600,
            timeout=50,
            response_format={"type": "json_object"},
            messages=[
                dict(
                    role="user",
                    content=[
                        dict(type="text", text=t["prompt"]),
                        dict(
                            type="image_url",
                            image_url={"url": "data:image/png;base64," + image},
                        ),
                    ],
                )
            ],
        )
        ids = json.loads(r["choices"][0]["message"]["content"])["lots"]
        if (
            not isinstance(ids, list)
            or not all(type(i) == int and 1 <= i <= len(t["lots"]) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            ids = []
        if r["model"] != MODEL or r["usage"].get("cost") is None:
            raise ValueError("모델 또는 비용 확인 필요")
        tmp = f.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                dict(ids=sorted(ids), cost=r["usage"]["cost"], digest=t["digest"])
            )
        )
        tmp.replace(f)
        print(t["name"], sorted(ids), t["expected"], flush=True)

    todo = [t for t in queue if "digest" in t and t["control"]] + [
        t for t in queue if "digest" in t and not t["control"]
    ][:limit]
    with ThreadPoolExecutor(5) as pool:
        for i in range(0, len(todo), 5):
            list(pool.map(one, todo[i : i + 5]))


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("root", type=Path)
    a.add_argument("--limit", type=int)
    args = a.parse_args()
    for folder in ("lot-images", "lot-results"):
        (args.root / folder).mkdir(exist_ok=True)
    if args.limit is None:
        build(args.root)
    else:
        run(args.root, args.limit)
