import sys
import re
import shutil
import subprocess
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import report_map_images


class ReportMapImagesTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_map_config_timeout_ends_loading_and_allows_retry(self):
        html = (Path(__file__).resolve().parents[1] / "앱화면/real-estate-search.html").read_text()
        names = (
            "validKakaoMapConfig", "resolveKakaoMapConfig", "loadKakaoMapSdkScript", "loadKakaoMapApi",
            "loadMapApi", "waitForMapStep", "appendMapRetryButton", "zippickReportMapLoadingHtml",
            "mountZippickReportMap",
        )
        helpers = [re.search(
            rf"^    (?:async )?function {name}\([^\n]*\) \{{.*?^    \}}", html, re.M | re.S,
        ).group() for name in names]
        script = "\n".join(helpers) + r'''
const assert = require('node:assert/strict');
const timers = require('node:timers');
const nativeAbortSignal = globalThis.AbortSignal;
const AbortSignal = {timeout(ms) {
  assert.equal(ms, 5000);
  return nativeAbortSignal.timeout(10);
}};
const keepAlive = timers.setTimeout(() => assert.fail('map load never settled'), 1000);
const setTimeout = (callback, ms) => timers.setTimeout(callback, Math.min(ms, 20));
const window = {};
const warnings = [];
const console = {warn: (...args) => warnings.push(args)};
let candidateMapApiPromise = null;
const zippickReportMapInstances = new WeakMap();
const loadLocalKakaoMapConfig = async () => null;
const zippickReportMapItem = () => ({name: '신길센트럴자이'});
const geocodeCandidate = async () => ({latitude: 37.5, longitude: 126.9});
const candidateDisplayName = item => item.name;
const mountZippickReportStationDistance = async () => null;
const mountZippickReportSchoolDistance = async () => {};
const mountZippickReportRedevelopmentZones = async () => {};
const requestAnimationFrame = callback => callback();
const spinnerHtml = () => '<span class="loading-spinner"></span>';
let configRequests = 0;
let sdkRequests = 0;
let removedScripts = 0;
const fetch = async (url, {signal}) => {
  assert.equal(url, '/api/map-config');
  configRequests++;
  if (configRequests === 1) {
    return {ok: true, json: () => new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), {once: true});
    })};
  }
  return {ok: true, json: async () => ({configured: true, appKey: 'test-key'})};
};
class Element extends EventTarget {
  dataset = {};
  attrs = {};
  children = [];
  isConnected = true;
  readyButton = null;
  constructor(tag = 'div') { super(); this.tag = tag; }
  getClientRects() { return [1]; }
  setAttribute(key, value) { this.attrs[key] = value; }
  hasAttribute(key) { return key in this.attrs; }
  remove() { if (this.tag === 'script') removedScripts++; }
  replaceChildren() { this.children = []; }
  appendChild(child) { this.children.push(child); }
  set innerHTML(html) { this.html = html; this.children = [new Element()]; }
  get firstElementChild() { return this.children[0]; }
}
const document = {
  createElement: tag => new Element(tag),
  head: {appendChild(script) {
    sdkRequests++;
    if (sdkRequests === 1) return;
    window.kakao = {maps: {
      load: callback => callback(), services: {Geocoder: class {}},
      Map: class {}, LatLng: class {}, CustomOverlay: class {},
    }};
    queueMicrotask(() => script.dispatchEvent(new Event('load')));
  }},
};
(async () => {
  const top = new Element();
  const nearby = new Element();
  nearby.setAttribute('data-zpr-map-redevelopment', 'true');
  await Promise.all([mountZippickReportMap(top), mountZippickReportMap(nearby)]);
  assert.equal(configRequests, 1);
  for (const map of [top, nearby]) {
    assert.equal(map.dataset.zprMapState, 'error');
    assert.equal(map.attrs['aria-busy'], 'false');
    assert.equal(map.firstElementChild.firstElementChild.textContent, '지도 다시 불러오기');
  }
  assert.equal(warnings[0][1], 'MAP_CONFIG_TIMEOUT');
  assert.equal(sdkRequests, 0);
  await mountZippickReportMap(top);
  assert.equal(configRequests, 1);
  const retry = () => top.firstElementChild.firstElementChild.dispatchEvent(new Event('click'));
  retry();
  assert.equal(top.dataset.zprMapState, 'loading');
  await new Promise(resolve => timers.setTimeout(resolve, 40));
  assert.equal(top.dataset.zprMapState, 'error');
  assert.equal(removedScripts, 1);
  retry();
  nearby.firstElementChild.firstElementChild.dispatchEvent(new Event('click'));
  await new Promise(resolve => timers.setTimeout(resolve, 0));
  assert.equal(configRequests, 3);
  assert.equal(sdkRequests, 2);
  for (const map of [top, nearby]) {
    assert.equal(map.dataset.zprMapState, 'ready');
    assert.equal(map.attrs['aria-busy'], 'false');
  }
  timers.clearTimeout(keepAlive);
})().catch(error => { process.stderr.write(String(error.stack)); process.exit(1); });
'''
        result = subprocess.run(["node"], input=script, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_pdf_preserves_available_tiles_and_continues_when_maps_are_incomplete(self):
        html = (Path(__file__).resolve().parents[1] / "앱화면/real-estate-search.html").read_text()
        helper = re.search(r"    async function preparePdfReportMaps\(root\) \{.*?\n    \}", html, re.S).group()
        script = helper + r'''
const assert = require('node:assert/strict');
const location = {href:'https://example.test/'};
const tile = 'http://mts.kakaocdn.net/api/v1/tile/tiles/1.png';
const elements = [0,1].map(() => ({tagName:'IMG',currentSrc:tile,src:tile,style:{},
  removeAttribute(name) { if(name === 'src') this.src = ''; },
  async decode() { assert.equal(this.src,'data:image/png;base64,dGlsZQ=='); }
}));
elements.push({tagName:'DIV',style:{},background:`url("${tile}")`});
const map = {dataset:{},querySelectorAll:() => elements};
const root = {querySelectorAll:() => [map]};
async function mountZippickReportMap() {
  assert.fail('PDF 저장 중 지도를 다시 불러오면 안 된다');
}
const getComputedStyle = element => ({backgroundImage:element.background || 'none'});
class FileReader {
  readAsDataURL() { this.result='data:image/png;base64,dGlsZQ==';this.onload(); }
}
let calls=0;
let fetch = async url => {
  assert.notEqual(map.dataset.zprMapState,'ready');
  assert.equal(url,`/api/report-map-image?url=${encodeURIComponent(tile)}`);
  calls++; return {ok:true,blob:async()=>({})};
};
(async()=>{
  await preparePdfReportMaps(root);
  assert.equal(calls,1,'같은 타일은 한 번만 읽어야 한다');
  assert.equal(elements[2].style.backgroundImage,'url("data:image/png;base64,dGlsZQ==")');
  for (const state of ['loading', 'error', 'empty', undefined]) {
    map.dataset.zprMapState = state;
    elements.forEach(element => { if(element.tagName === 'IMG') element.src = tile; });
    fetch = async()=>({ok:false});
    await preparePdfReportMaps(root);
    assert.equal(elements[0].style.visibility,'hidden');
    assert.equal(elements[0].src,'');
    assert.equal(elements[2].style.backgroundImage,'none');
  }
  fetch = async()=>{ throw new Error('network failure'); };
  await preparePdfReportMaps(root);
  fetch = async()=>({ok:true,blob:async()=>({})});
  elements[0].decode = async()=>{ throw new Error('broken tile'); };
  await preparePdfReportMaps(root);
  assert.equal(elements[0].style.visibility,'hidden');
})().catch(error=>{console.error(error);process.exit(1)});
'''
        result = subprocess.run(["node"], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_only_map_images_can_be_requested(self):
        invalid = [
            "https://127.0.0.1/private.png", "file:///etc/passwd",
            "https://mts.kakaocdn.net.evil.test/api/v1/tile/a.png",
            "https://user@mts.kakaocdn.net/api/v1/tile/a.png",
            "https://mts.kakaocdn.net:443/api/v1/tile/a.png",
            "https://mts.kakaocdn.net/api/v1/tile/../private.png",
            "https://mts.kakaocdn.net/api/v1/tile/%2e%2e/private.png",
            "https://mts.kakaocdn.net/api/v1/tile/a.svg",
            "https://t1.kakaocdn.net/other/a.png",
            "https://mts.kakaocdn.net/api/v1/tile/a.png?url=http://localhost",
        ]
        with patch.object(report_map_images, "build_opener") as opener:
            for url in invalid:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    report_map_images.fetch_image(url)
            opener.assert_not_called()

    def test_tile_is_loaded_over_https_without_redirects(self):
        response = MagicMock()
        response.headers = Message()
        response.headers["Content-Type"] = "image/png"
        response.read.return_value = b"image-bytes"
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch.object(report_map_images, "build_opener", return_value=opener) as build:
            self.assertEqual(report_map_images.fetch_image(
                "http://mts.kakaocdn.net/api/v1/tile/PNGSD02/v26/4/994/455.png"
            ), (b"image-bytes", "image/png"))
        self.assertIsInstance(build.call_args.args[0], report_map_images.NoRedirect)
        self.assertEqual(opener.open.call_args.args[0].full_url,
                         "https://mts.kakaocdn.net/api/v1/tile/PNGSD02/v26/4/994/455.png")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 10)

    def test_html_and_oversized_responses_are_rejected(self):
        for mime, body in [("text/html", b"<html>"),
                           ("image/png", b"x" * (report_map_images.MAX_IMAGE_BYTES + 1)),
                           ("image/png", b"")]:
            with self.subTest(mime=mime, size=len(body)):
                response = MagicMock()
                response.headers = Message()
                response.headers["Content-Type"] = mime
                response.read.return_value = body
                opener = MagicMock()
                opener.open.return_value.__enter__.return_value = response
                with patch.object(report_map_images, "build_opener", return_value=opener):
                    with self.assertRaises(ValueError):
                        report_map_images.fetch_image("https://tile.openstreetmap.org/1/1/1.png")


if __name__ == "__main__":
    unittest.main()
