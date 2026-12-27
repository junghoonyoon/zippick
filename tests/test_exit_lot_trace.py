from shapely import box, STRtree
from verify_exit_lots import check


def test_trace_holds_ambiguous_lots_and_checks_half():
    base = box(0, 0, 10, 10)
    other = box(10, 0, 20, 10)
    case = dict(
        expected=[1, 2],
        lots=[base.wkb_hex, other.wkb_hex],
        name="테스트",
        labels=["테스트아파트"],
        building=box(3, 2, 17, 8).wkb_hex,
        day="2026-12-24",
        digest="example",
    )

    def test_result(x, ids):
        return check(
            case,
            ids,
            STRtree([box(x - 250, -245, x + 250, 255)]),
            [{"https://www.openstreetmap.org/copyright"}],
        )

    assert test_result(260, [1])[0] == "AI와 건물 좌표 불일치"
    assert test_result(260, [1, 2])[0] == "절반 부근"
    assert test_result(258, [1, 2])[0] == "거리 변화에 따라 절반 판정 달라짐"
    result = test_result(266, [1, 2])[1]
    assert (
        result["percent"] == 20
        and not result["overHalf"]
        and result["parcelCount"] == 2
    )
    case["building"] = box(3, 2, 10.5, 8).wkb_hex
    assert test_result(266, [1, 2])[0] == "도로 등 다른 필지 가능성"
