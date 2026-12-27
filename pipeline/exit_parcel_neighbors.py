"""Index nearby cadastral lots for the missing-outline cohort. Offline only."""

import csv, json, shutil, tempfile, zipfile, sys
from pathlib import Path
import numpy as np
import shapely as s
import shapefile
from pyproj import CRS
import build_exit_site_overlap as ex


def cases(root):
    records = json.loads((root / "ai-sites.json").read_text())
    byid = {k.split("\x1f")[1]: k for k in records}
    with open("docs/exit-map-review-20261226.csv", encoding="utf-8-sig") as f:
        ids = [row[1] for row in csv.reader(f) if row[9].startswith("대표 필지의 80%")]
    assert len(set(ids)) == len(ids) == 4699
    with open("docs/exit-map-boundary-check.csv", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))[1:]
    controls = sorted(rows, key=lambda r: abs(float(r[3]) - 50))[:32]
    return [
        (byid[i], records[byid[i]], i not in ids)
        for i in ids + [r[0] for r in controls]
    ]


def build(root, data=None, output="neighbor-lots"):
    if data is None:
        data = cases(root)
    from prepare_exit_maps import read_buildings

    archives = sorted(Path.home().glob("Downloads/AL_D010_*_20261109.zip"))
    if {p.name.split("_")[2] for p in archives} != {"11", "28", "41"}:
        raise ValueError("검증용 건물 원본 누락")
    if any(control for _, _, control in data):
        read_buildings(
            root,
            archives,
            {v["pnu"].encode() for _, v, control in data if control},
            "control-buildings.json",
        )
    lots = {}
    for archive in sorted(Path.home().glob("Downloads/AL_D002_*_20261108.zip")):
        region = archive.name.split("_")[2]
        subset = [
            (k, s.from_wkb(v["geom"]))
            for k, v, _ in data
            if v["pnu"].startswith(region)
        ]
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                if not member.endswith(".shp"):
                    continue
                stem = member[:-4]
                crs = CRS.from_wkt(
                    z.read(stem + ".prj").decode("utf-8-sig")
                ).to_string()
                proj = ex.projector(ex.sites.TO_METRES, crs)
                geom = [s.transform(g, proj, interleaved=False) for k, g in subset]
                idx = s.STRtree(s.envelope(s.buffer(geom, 35)))
                offsets = (
                    np.frombuffer(z.read(stem + ".shx"), dtype=">u4", offset=100)[
                        ::2
                    ].astype("int64")
                    * 2
                    + 12
                )
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "lots.shp"
                    with z.open(member) as src, path.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    raw = np.memmap(path, mode="r", dtype="u1")
                    path.with_suffix(".shx").write_bytes(z.read(stem + ".shx"))
                    with shapefile.Reader(
                        shp=str(path), shx=str(path.with_suffix(".shx"))
                    ) as reader:
                        # Use the archive's index to avoid a sequential scan for each hit.

                        for start in range(0, len(offsets), 50000):
                            off = offsets[start : start + 50000]
                            bounds = (
                                raw[off[:, None] + np.arange(32)].copy().view("<f8")
                            )
                            hits = idx.query(s.box(*bounds.T))
                            if not len(hits[0]):
                                continue
                            for i in np.unique(hits[0]):
                                try:
                                    g = ex.sites.projected(
                                        reader.shape(int(i) + start).__geo_interface__,
                                        crs,
                                    )
                                except (ValueError, TypeError):
                                    continue
                                if g.area < 5:
                                    continue
                                for j in hits[1, hits[0] == i]:
                                    k, p = subset[j]
                                    if p.distance(g) < 30:
                                        lots.setdefault(k, []).append(g.wkb_hex)
                print(stem, len(lots), flush=True)
    assert all(k in lots for k, _, _ in data)
    tmp = root / (output + ".tmp")
    tmp.write_text(json.dumps(lots))
    tmp.replace(root / (output + ".json"))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
