// Run the same view functions as the shipped page on each scored selection.
// Usage: node scripts/audit-apartment-render.mjs inventory.ndjson scores-*.ndjson
import fs from "node:fs";
import readline from "node:readline";
import vm from "node:vm";
const source=fs.readFileSync(new URL("../앱화면/real-estate-search.html",import.meta.url),"utf8");
const functions=[
  "aptMarketCandidate", "locationScoreRefreshPayload", "candidateBuildingAgeMeta",
  "candidateLocationScoreNumber","candidateReadonlyScoreBadgeHtml","candidateMapMarkerScoreText",
  "comparisonNumber","comparisonTotalScoreCellHtml","locationScoreSheetHtml","candidateMapDisplayPrice",
  "compactDealDate","policyMoney","zippickTradeAreaScope","zippickAreaContains","zippickLatestTradeDetails",
  "syncCandidateMarketFacts","aptReportContextParams","zpNum","zippickReportAreaKey","candidateHeadlinePrice",
  "recentQuarterStats","tradeWindowLabel","marketPeriod","shiftMarketPeriod"
];
const script=functions.map(name=>{
  const match=source.match(new RegExp("^    function "+name+"\\([^\\n]*\\) \\{.*?^    \\}","ms"));
  if(!match) throw Error(name);
  return match[0];
});
const view=vm.createContext({URLSearchParams});
vm.runInContext([source.match(/^    const esc = .*$/m)[0],source.match(/^    const HEADLINE_MIN_QUARTER_TRADES = .*$/m)[0],...script].join("\n"),view);
const lines=path=>readline.createInterface({input:fs.createReadStream(path),crlfDelay:Infinity});
const entities=new Map(), missing=new Set(), counts={}, issues=[];
function count(k){counts[k]=(counts[k]||0)+1}
for await(const line of lines(process.argv[2])){
  const {index,entity:e,sizes,manual}=JSON.parse(line);
  if (e.aggregate){count("aggregates");continue}
  if (!e.district){count("groupsWithoutDistrict");continue}
  entities.set(index,e);
  if(!sizes.length && !manual.length)count("withoutArea");
  for(const a of [...sizes,...manual])missing.add(JSON.stringify([index,a]));
}
for(const file of process.argv.slice(3))for await(const line of lines(file)){
  const [i,a,price,date,area,floor,age,score,signal,comparison,mid,avg,status,months,quantity,rent,flow,errors]=JSON.parse(line);
  const e=entities.get(i);
  if(!e)continue;
  if(!missing.delete(JSON.stringify([i,a])))throw Error("Unexpected or duplicate selection "+i+" "+a);
  const label=String(a),year=Number((e.approvedAt||"").slice(0,4))||0;
  const row={...e,region:e.district,areaLabel:label,buildYear:year,buildingAge:age,
    latestDealPriceEok:price,latestDealExclusiveArea:area,latestDealDate:date,latestDealFloor:floor,
    recentAveragePriceEok:avg,midPriceEok:mid,tradeLookbackMonths:months,transactionCount:quantity,
    latestTradeStatus:price?"available":"no_selected_area_trade",priceIdentityVerified:!!price,
    locationScore:{score,status},signals:{score:signal}};
  row.tradeAreaScope=view.zippickTradeAreaScope(row);
  const card=view.aptMarketCandidate({}, {candidate:row,resolvedArea:label,tradeAreaScope:row.tradeAreaScope});
  const sheet=view.locationScoreRefreshPayload(card);
  const report=view.aptReportContextParams(card);
  const trade=view.zippickLatestTradeDetails(card);
  const badge=view.candidateReadonlyScoreBadgeHtml(card);
  const table=view.comparisonTotalScoreCellHtml(card);
  const marker=view.candidateMapMarkerScoreText(card);
  const detail=view.locationScoreSheetHtml(card);
  const scoreText=score==null?"":score+"점";
  if (marker!==scoreText || (score==null ? badge||!table.includes("판단불가")||detail.includes("location-score-total")
      : !badge.includes("종합 "+scoreText)||!table.includes(scoreText)||!detail.includes('class="location-score-total">'+score+"<")))errors.push("score render");
  if([report.get("area_label"),sheet.areaLabel].some(value=>
      view.zippickReportAreaKey({...row,tradeAreaScope:null,areaLabel:value})!==view.zippickReportAreaKey(row))
      ||view.zippickReportAreaKey(row)!==view.zippickReportAreaKey(card))errors.push("area");
  if((trade.price||null)!==price || (sheet.latestDealPriceEok||null)!==price ||
     (price && (view.candidateMapDisplayPrice(card).value!==view.policyMoney(price)||trade.date!==date||
     trade.area!==area||trade.floor!==String(floor??"")||!view.zippickAreaContains(row.tradeAreaScope,area)))) errors.push("trade");
  if(sheet.buildingAge!==age||sheet.buildYear!==year||view.candidateBuildingAgeMeta(row)!==view.candidateBuildingAgeMeta(card))errors.push("age render");
  if([status,comparison,rent,flow].some(v=>v==="error"||v==="api_error"))errors.push("source");
  if(!year)count("unknownYear");
  if(!price && score!=null)errors.push("unexpected score");
  if(price && score==null)count("insufficientScore");
  count(typeof a==="number"?"sizes":"catalogueBands");
  count(price?"priced":"noPrice");
  if(errors.length)issues.push([i,e.name,a,errors]);
}
console.log({entities:entities.size,...counts,missing:missing.size,issues:issues.length});
if(issues.length||missing.size){
  console.error(issues.slice(0,12),[...missing].slice(0,8));
  process.exitCode=1;
}
