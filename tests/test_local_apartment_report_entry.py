"""A loopback-only entry opens the existing live modal with exact identity/area."""
import json,re,subprocess
from pathlib import Path

HTML=Path(__file__).resolve().parents[1]/'앱화면/real-estate-search.html'

def test_local_entry_keeps_identity_and_decimal_area_and_cannot_open_on_production():
    source=HTML.read_text();functions=[]
    for name in ['localApartmentReportTarget','openLocalApartmentReport','aptReportContextParams','zippickTradeAreaScope','zpNum']:
        functions.append(re.search(r'^    function '+name+r'\(.*?^    \}',source,re.M|re.S).group())
    script='\n'.join(functions)+r'''
const assert=require('node:assert/strict');let calls=[];
function openAptReport(...args){calls.push(args);}
const query='?'+new URLSearchParams({apartment_report:'1',apartment_id:'41135100006261',name:'한솔마을(4단지)(주공)',region:'성남분당구',legal_dong:'정자동',jibun:'102',area:'35.3'});
const target=localApartmentReportTarget(query,'127.0.0.1');
assert.ok(openLocalApartmentReport(target));
assert.deepEqual(calls[0],['한솔마을(4단지)(주공)','성남분당구',null,{apartmentId:'41135100006261',legalDong:'정자동',jibun:'102',areaLabel:'35.3㎡'}]);
assert.equal(aptReportContextParams(target.context).get('area_label'),'35.3㎡');
assert.equal(localApartmentReportTarget(query,'maesuhalkkayo.exe.xyz'),null);
assert.equal(localApartmentReportTarget(query.replace('area=35.3','area=NaN'),'localhost'),null);
assert.equal(localApartmentReportTarget(query.replace('41135100006261','javascript:alert(1)'),'localhost'),null);
assert.equal(localApartmentReportTarget(query.replace('apartment_report=1','apartment_report=0'),'localhost'),null);
assert.equal(openLocalApartmentReport(null),false);assert.equal(calls.length,1);
'''
    result=subprocess.run(['node'],input=script,text=True,capture_output=True)
    assert result.returncode==0,result.stderr
