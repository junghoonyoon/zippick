"""Prepare station map review candidates using public GIS archives, offline."""

import argparse
import collections
import json
import shutil
import struct
import tempfile
import zipfile
from datetime import date
from pathlib import Path

import build_exit_site_overlap as ex
import shapefile
from pyproj import CRS
from shapely import Point, STRtree, from_wkb


def read_buildings(root, archives, wanted, filename):
    b = collections.defaultdict(list)
    for file in archives:
        with zipfile.ZipFile(file) as z:
            for member in z.namelist():
                if not member.endswith(".dbf"):
                    continue
                stem = member[:-4]
                crs = CRS.from_wkt(
                    z.read(stem + ".prj").decode("utf-8-sig")
                ).to_string()
                with z.open(member) as f:
                    n, h, l = struct.unpack_from("<IHH", f.read(32), 4)
                    meta = f.read(h - 32)
                    cols = [meta[i + 16] for i in range(0, h - 33, 32)]
                    assert cols[:3] == [9, 28, 19] and len(cols) == 29
                    selected = []
                    for start in range(0, n, 8000):
                        count = min(n - start, 8000)
                        buf = f.read(l * count)
                        assert len(buf) == l * count
                        for j in range(count):
                            pos = j * l
                            s = buf[pos + 38 : pos + 57]
                            if s in wanted and buf[pos] != 42:
                                selected.append((start + j, s.decode()))
                print(stem, len(selected))
                with tempfile.TemporaryDirectory() as folder:
                    for ext in (".dbf", ".shp", ".shx"):
                        with (
                            z.open(stem + ext) as a,
                            open(folder + "/b" + ext, "wb") as o,
                        ):
                            shutil.copyfileobj(a, o)
                    with shapefile.Reader(
                        folder + "/b.shp", encoding="cp949", encodingErrors="replace"
                    ) as reader:
                        for i, s in selected:
                            row = reader.record(i)
                            try:
                                g = ex.sites.projected(
                                    reader.shape(i).__geo_interface__, crs
                                )
                            except (ValueError, TypeError) as err:
                                print("invalid", s, type(err).__name__)
                                b[s].append(None)
                                continue
                            b[s].append([row[24], row[25], row[9], row[26], g.wkb_hex])
                (root / (filename + ".tmp")).write_text(
                    json.dumps(b, ensure_ascii=False)
                )
    (root / (filename + ".tmp")).replace(root / filename)
    print("done", len(b))
    return b


def prepare(root, home):
    root.mkdir(parents=True, exist_ok=True)

    d = ex.read_snapshot(ex.EXIT_PATH)
    e = ex.catalogue()
    if ex.sites.shared_data.status().get("status") not in {"ready", "primary"}:
        raise RuntimeError("공용 원본 연결 상태를 확인하세요.")
    targets = {
        k for k, v in d["records"].items() if v["status"] == "whole_site_missing"
    }
    p = ex.work_inputs([k for k in e if k], e, date.today())
    wanted = {s for k in p for s in p[k][0]}
    owners = collections.Counter(s for v, _ in p.values() for s in set(v))
    cadastre = sorted(home.glob("AL_D002_*_20261108.zip"))
    archives = sorted(home.glob("AL_D010_*_20261109.zip"))
    for files in (cadastre, archives):
        if {f.name.split("_")[2] for f in files} != {"11", "28", "41"}:
            raise ValueError("수도권 원본 누락")
    r = ex.sites.cadastral_parcels(cadastre, wanted)
    lookup = ex.kakao_station_distances.cached_station_lookup()
    out = {}
    for k in p:
        s = next((s for s in reversed(p[k][0]) if s in r), None)
        if not s:
            continue
        site = ex.sites.projected(r[s]["geometry"], r[s]["crs"])
        obj = e[k]
        st = lookup(obj) or {}
        out[k] = dict(
            target=k in targets,
            name=obj["name"],
            aliases=obj.get("aliases"),
            households=obj.get("households"),
            pnu=s,
            n=owners[s],
            geom=site.wkb_hex,
            station=[
                st.get("nearestStationLongitude"),
                st.get("nearestStationLatitude"),
                st.get("nearestStationName"),
            ],
        )
    print("sites", len(out))
    (root / "ai-sites.json").write_text(json.dumps(out, ensure_ascii=False))
    wanted = {out[k]["pnu"].encode() for k in targets if k in out}
    b = read_buildings(root, archives, wanted, "ai-buildings.json")

    def read(name):
        return json.loads((root / name).read_text())

    sites = out
    build = b
    osm = read("exits.json")
    p = ex.projector("EPSG:4326", ex.sites.TO_METRES)
    exits = [f for f in osm["features"] if f["properties"].get("ref")]
    idx = STRtree([Point(*p(*f["geometry"]["coordinates"])) for f in exits])
    maps, features = ex.mapped_boundaries(root / "osm-complex-boundaries.json")
    rows = []
    owners = collections.Counter()
    for key, r in sites.items():
        g = from_wkb(r["geom"])
        i = int(idx.nearest(g))
        d = g.distance(idx.geometries[i])
        b = build.get(r["pnu"], [])
        names = collections.Counter(a[0] for a in b if a and a[2] == "공동주택")
        polys = [
            int(j)
            for j in maps.query(g, predicate="intersects")
            if maps.geometries[j].intersection(g).area > g.area * 0.8
        ]
        for j in polys:
            owners[j] += 1
        if not r["target"]:
            continue
        rows.append(
            [round(d, 1), key, r["name"], r["n"], dict(names), polys, r["station"]]
        )
    rows.sort()
    for row in rows:
        row[5] = [
            [
                j,
                features[j]["name"],
                owners[j],
                round(
                    maps.geometries[j].area / from_wkb(sites[row[1]]["geom"]).area, 2
                ),
            ]
            for j in row[5]
        ]
    (root / "ai-ranked.json").write_text(json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--archives", type=Path, default=Path.home() / "Downloads")
    args = parser.parse_args()
    prepare(args.root, args.archives)
