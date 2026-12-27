"""Small map viewports must leave room for both ends of the walking route."""

from test_report_loading import run_js


def test_mobile_candidate_map_route_fits_both_labels_and_the_toolbar():
    run_js(["mobileStationRoutePadding"], r"""
// At 320px the 130px separation in the Jeongneung view falls to 65px
// if fixed side margins make the map zoom out one more level.
for (const apartmentOnLeft of [true, false]) {
  for (const [width, apartmentWidth] of [[320,134],[360,134],[390,144],[430,146]]) {
    const apartment = {width:apartmentWidth, height:85};
    const stationWidth = 110, railWidth = 48;
    const [top,right,bottom,left] = mobileStationRoutePadding({
      apartmentOnLeft, apartment, stationWidth, railWidth, filterHeight:38,
      canvasHeight:523, sheetPadding:258,
    });
    const leftWidth = apartmentOnLeft ? apartmentWidth : stationWidth;
    const rightWidth = apartmentOnLeft ? stationWidth : apartmentWidth;
    assert(left > leftWidth / 2);
    assert(right >= rightWidth / 2 + railWidth + 10);
    assert(width - left - right >= 130);
    assert(top >= 10 + 38 + apartment.height * 1.2);
    assert(bottom >= 234 && 523 - top - bottom >= 80);
  }
}
""")
