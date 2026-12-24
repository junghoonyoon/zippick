// Offline check. Arguments: baseline HTML, current HTML, inventory, history.gz, buildings.gz, data*.gz.
// The two HTML versions run on the same row. Only report text is allowed to differ.
import fs from 'node:fs';
import vm from 'node:vm';
import readline from 'node:readline';
import zlib from 'node:zlib';
import assert from 'node:assert/strict';

function loadPage(path) {
  const html = fs.readFileSync(path, 'utf8');
  const context = vm.createContext({URLSearchParams, Intl, currentBudgetData:null, compareCandidateCart:new Map(), aptCandidateResults:new Map(),
    candidateMapEntries:[],candidateMapLocatedEntries:[], currentAptSearchItems:[], currentAptSearchRivalItems:[]});
  const definitions = html.match(/^    (?:async )?function \w+\([^\n]*\) \{[ \t]*\n[\s\S]*?^    \}/gm);
  const constants = html.match(/^    const (?:esc|compactText|SPARKLINE_WINDOW_MONTHS|ZP_\w+|ZIPPICK_\w+|HEADLINE_MIN_QUARTER_TRADES) = (?:[^{\[\n].*?$|[\[{]\n[\s\S]*?^    [\]}];)/gm);
  const spinner = html.match(/^    const spinnerHtml = [\s\S]*?^    };$/m)[0];
  vm.runInContext([...constants, spinner, ...definitions].join('\n'), context);
  return context;
}

function render(page, row) {
  const verdict = page.zippickWeightedPurchaseVerdict(row, page.zippickCommonPurchaseVerdict(row));
  const header = page.zippickCommonDecisionHtml(row, verdict);
  const html = page.candidateZippickReportHtml(row);
  assert(html.includes(header), "Report did not render its verdict for "+row.name+" "+row.areaLabel);
  return {header,html,verdict};
}

const [before, after, inventory, history, buildings, ...files] = process.argv.slice(2);
const pages = [before, after].map(loadPage);
assert(files.length, "Expected inventory, history, buildings and at least one area file");
async function* records(path) {
  const input = fs.createReadStream(path);
  const lines = readline.createInterface({input:path.endsWith('.gz') ? input.pipe(zlib.createGunzip()) : input, crlfDelay:Infinity});
  for await (const line of lines) yield JSON.parse(line);
}

const textOf = value => value.replace(/<[^>]*>/g,' ').replace(/\s+/g,' ').trim();
const normalize = value => value.replace(/[\s.,·!。?'‘’“”]/g,'');
const sentences = value => textOf(value).split(/(?<=[.!?。])\s+/).map(normalize).filter(Boolean);
function repeated(html) {
  const heading = new Set(), reasons = new Set(), duplicates = new Set();
  for (const [,tag,content] of html.matchAll(/<(h[345]|p)\b[^>]*>([\s\S]*?)<\/\1>/g)) {
    const title = tag.startsWith('h');
    for (const line of sentences(content)) {
      if (title ? reasons.has(line) || heading.has(line) : heading.has(line)) duplicates.add(line);
      (title ? heading : reasons).add(line);
    }
  }
  const seen = new Set();
  for (const [,content] of html.matchAll(/<p class="zpr-rating-comment">([\s\S]*?)<\/p>/g)) {
    for (const line of sentences(content)) {
      if (seen.has(line)) duplicates.add(line);
      seen.add(line);
    }
  }
  return [...duplicates];
}

const keyOf = (id,area) => JSON.stringify([id,area]);
const histories = new Map(), pending = new Set(), entities = new Map(), facts = new Map(), unpriced = new Set();
const summary = {registered:0, grouped:0, noDistrict:0, noArea:0, measured:0, bands:0,
  checked:0, before:0, after:0, scoreDiff:0, layoutDiff:0, headerChanged:0};
for await (const {index,entity,sizes,manual} of records(inventory)) {
  summary.registered++;
  if (entity.aggregate) { summary.grouped++; continue; }
  if (!entity.district) { summary.noDistrict++; continue; }
  if (!sizes.length && !manual.length) { unpriced.add(index); summary.noArea++; }
  entities.set(index, entity);
  for (const area of [...sizes,...manual]) pending.add(keyOf(index,area));
  summary.measured+=sizes.length;
  summary.bands+=manual.length;
}
for await (const [id,area,result] of records(history)) {
  assert(!histories.has(keyOf(id,area)) && pending.has(keyOf(id,area)));
  histories.set(keyOf(id,area),JSON.stringify(result));
}
for await (const [id,extra] of records(buildings)) {
  assert(!facts.has(id) && entities.has(id));
  facts.set(id,JSON.stringify(extra));
}
assert.equal(facts.size,entities.size);
const structure = html => (html.match(/<[^>]*>/g)||[]).join('');
const groups = new Map();
const csv = fields => fields.map(value=>'"'+String(value??'').replaceAll('"','""')+'"').join(',')+'\n';
process.stdout.write('\ufeff'+csv(['목록 번호','단지명','지역','면적 또는 구간','종합점수','판정','수정 전 중복 문장 수','수정 후 중복 문장 수','점수와 등급 유지','화면 구조 유지','판단 제목','가격 근거','거주 근거','거래 근거','생활권 근거','단지 변화 근거','매수 여건 점수','수정 후 중복 문장']));
for (const file of files) {
  for await (const [id,area,item] of records(file)) {
    const key = keyOf(id,area);
    assert(pending.delete(key),'Unknown or repeated area '+key);
    assert(histories.has(key),'Missing liquidity history '+key);
    item.liquidityHistory = JSON.parse(histories.get(key));
    const entity = entities.get(id);
    assert.equal(item.apartmentId,entity.apartmentId);
    Object.assign(item,JSON.parse(facts.get(id)));
    const [old,next] = pages.map(p=>render(p,structuredClone(item)));
    const scoreSame = JSON.stringify(old.verdict)===JSON.stringify(next.verdict);
    const layoutSame = structure(old.html)===structure(next.html);
    const previous = repeated(old.html), current = repeated(next.html);
    summary.checked++;
    if (old.header!==next.header) summary.headerChanged++;
    if (previous.length) summary.before++;
    if (current.length) summary.after++;
    if (!scoreSame) summary.scoreDiff++;
    if (!layoutSame) summary.layoutDiff++;
    for (const line of current) groups.set(line,(groups.get(line)||0)+1);
    const title = textOf(next.header.match(/<h3[^>]*>([\s\S]*?)<\/h3>/)?.[1]||'');
    const comments = [...next.header.matchAll(/<p class="zpr-rating-comment">([\s\S]*?)<\/p>/g)].map(match=>textOf(match[1]));
    process.stdout.write(csv([id,item.name,item.region,area,item.locationScore.score,next.verdict.label,
      previous.length,current.length,scoreSame,layoutSame,title,...comments.slice(0,4),comments.slice(4).join(" "),next.verdict.purchaseAssessment?.score,current.join(" / ")]));
  }
  console.error(file,summary.checked);
}
// A site without a known size has no purchase verdict. Check the redevelopment-only view separately.
summary.renewalOnly = 0;
summary.noRenewalModel = 0;
for (const id of unpriced) {
  const entity = entities.get(id);
  const row = {...entity, ...JSON.parse(facts.get(id)), reportScope:"renewal_only", region:entity.district,
    priceComparison:{status:"unavailable"}, priceDataCollection:{status:"no_trade_area"}};
  if (!pages[1].zippickReconstructionModel(row)) { summary.noRenewalModel++; continue; }
  const [old,next] = pages.map(p=>p.candidateZippickReportHtml(structuredClone(row)));
  if (structure(old)!==structure(next)) summary.layoutDiff++;
  const current = repeated(next);
  if (current.length) console.error("No area",id,current);
  if (current.length) summary.after++;
  summary.renewalOnly++;
}
console.error(JSON.stringify({...summary,pending:pending.size,remaining:[...groups].sort((a,b)=>b[1]-a[1]).slice(0,12)}));
if (pending.size || summary.after || summary.scoreDiff || summary.layoutDiff) process.exitCode=1;
