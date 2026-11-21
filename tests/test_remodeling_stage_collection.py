import importlib.util
import json
from pathlib import Path

import pytest

SPEC=importlib.util.spec_from_file_location('collect_remodeling_stage_gaps',Path(__file__).resolve().parents[1]/'scripts/collect-remodeling-stage-gaps.py')
collector=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)


def history(contents=None):
    return '<h1>추진경과</h1>'+''.join('<li class="foldings-li "><span>'+stage+'</span><ul class="check-list01">'+
        (contents or {}).get(stage,'')+'</ul></li>' for stage in
        ['조합설립인가','시공사 선정','안전진단(1차)','도시계획심의','1차 안전성 검토(수직증축)',
         '건축심의','2차 안전성 검토(수직증축)','사업계획승인(리모델링 허가)','이주 및 철거','안전진단(2차)','착공','준공(사용검사)'])


def test_all_procedure_labels_in_an_empty_template_are_not_completed_milestones():
    assert collector.parse_history(history())==[]
    assert collector.parse_history(history({'조합설립인가':'<li>2020-12-17 조합설립인가</li>'}))==[
        {'stageLabel':'조합설립인가','sourceText':'2020-12-17 조합설립인가'}]


@pytest.mark.parametrize('page',['로그인이 필요합니다','<h1>추진경과</h1>',history().split('<li class="foldings-li ">')[0]])
def test_partial_and_failed_pages_are_not_saved_as_no_records(page):
    with pytest.raises(ValueError): collector.parse_history(page)


def test_quota_failure_is_preserved_and_stops_remaining_fetches(tmp_path,monkeypatch):
    source=tmp_path/'source.json';notices=tmp_path/'notices.json';report=tmp_path/'report.json'
    projects=[{'id':'cleanup:'+str(n),'projectTypeLabel':'리모델링','sourceId':'cleanup-business',
               'stageLabel':'','sourceUrl':'https://cleanup.seoul.go.kr/cafe/mainIndx.do?cafeUrl='+str(n)} for n in range(2)]
    source.write_text(json.dumps({'projects':projects}))
    previous={'projectId':projects[0]['id'],'status':'no_records','checkedAt':'2026-11-15'}
    notices.write_text(json.dumps({'projects':[{'id':'preserve-other-source'}],'stageChecks':[previous]}))
    monkeypatch.setattr(collector.development,'PATH',source)
    monkeypatch.setattr(collector.development,'NOTICES_PATH',notices)
    monkeypatch.setattr('sys.argv',['collect-remodeling-stage-gaps.py','--report',str(report)])
    calls=[]
    def limited(url):
        calls.append(url);raise RuntimeError('http_429')
    monkeypatch.setattr(collector,'fetch',limited)
    result=collector.main()
    assert len(calls)==1 and result['processed']==1 and result['unprocessed']==1
    assert result['counts']=={'connection_error':1}
    saved=json.loads(notices.read_text())
    assert saved['projects']==[{'id':'preserve-other-source'}]
    assert saved['stageChecks'][0]['status']=='connection_error'
    assert saved['stageChecks'][0]['lastSuccessfulCheck']==previous
    assert 'no_records' not in result['counts']
