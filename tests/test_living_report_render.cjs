const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const test = require("node:test");
const html = fs.readFileSync(path.join(__dirname, "../앱화면/real-estate-search.html"), "utf8");
const functions = ["LifestylePlanRating", "LifestyleChangeRatingData", "FutureSourceIsOfficial",
  "OfficialDetailUrl", "FutureSourceLink", "LivingProjectSourceUrl", "RailUnderReview",
  "ReviewRailReferences", "LivingTransportHtml", "LifestyleChangeHtml"].map(name =>
    html.match(new RegExp("    function zippick" + name + "\\(.*?\\n    }", "s"))[0]);
const render = new Function("esc", "zippickReportMapHtml", "zippickSectionRatingHtml",
  functions.join("\n") + "\nreturn zippickLifestyleChangeHtml;")(String, () => "", () => "");

if (require.main === module) {
  test("A cited scale page in a nearby Pyeongchon project must not interrupt the report", () => {
    const project = {name:"평촌", scalePage:2, scaleLabel:"구역 면적",
      scaleSourceUrl:"https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=641456", contributionScore:1.2};
    const analysis = {modelVersion:"living-area-v2-beta", briefing:{reason:"주거환경 변화"},
      planRating:{version:"living-area-plan-v10-beta", subScores:{housing:1.2},
        components:{housing:{inputs:[project],projectCount:1}}}};
    const result = render({futureTransformation:analysis});
    assert.match(result, /규모 근거 2쪽/);
    assert.match(result, /1\.20점 반영/);
    delete project.scalePage;
    assert.doesNotMatch(render({futureTransformation:analysis}), /규모 근거 2쪽/);
  });
}
module.exports = render;
