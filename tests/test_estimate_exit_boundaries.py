from shapely import box, Point, STRtree
from estimate_exit_boundaries import coverage, outline, ex


def test_only_lots_with_significant_building_overlap_join_site():
    p = box(0, 0, 10, 10)
    b = box(2, 1, 18, 9)
    assert outline(p, [b], [box(10, 0, 20, 10)]).area == 200
    assert outline(p, [b], [box(10, 0, 1000, 10)]) is None


def test_zero_needs_evidence_and_a_distance_margin():
    site = box(0, 0, 10, 10)

    def result(x, station, n=2):
        pts = [Point(x, 5), Point(x + 50, 5)][:n]
        return coverage(
            site,
            STRtree([p.buffer(250) for p in pts]),
            [{ex.OSM_SOURCE}] * n,
            STRtree([]),
            STRtree(pts),
            station,
        )[0]

    assert result(450, None) is None
    assert result(450, Point(400, 5), 1) is None
    assert result(270, Point(400, 5)) is None
    assert result(450, Point(400, 5))["percent"] == 0
    m = result(258, Point(320, 5))
    assert m["thresholdSensitive"] and not m["overHalf"]
