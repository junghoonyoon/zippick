"""Legacy command flags must never enable paid work in the local rules evaluator."""
import json
import sys

import pytest
import apartment_reconstruction as r
import evaluate_reconstruction_ai as cli
import reconstruction_ai as ai
import shared_data


@pytest.mark.parametrize('dry_run',[True,False])
def test_every_complex_is_recalculated_locally_without_a_key_or_request_budget(tmp_path,monkeypatch,dry_run):
    entities=[{'apartmentId':str(i),'name':f'단지{i}'} for i in range(5)]
    view={'method':'common_rules','paidCalls':0,'status':'ready','rows':[],
          'routeDecision':{'status':'deferred','method':None},'possibilityDecision':{'level':None},
          'rating':{'status':'insufficient','points':None}}
    monkeypatch.setattr(cli,'catalogue',lambda search:(entities,{}))
    monkeypatch.setattr(shared_data,'status',lambda:{'status':'ready','revision':'isolated-test'})
    monkeypatch.setattr(shared_data,'cache_path',lambda name:tmp_path/name)
    monkeypatch.setattr(ai.typesafe_jev,'configured',lambda:False)
    seen=[]
    def analyze(entity,**kwargs):
        seen.append(entity['apartmentId'])
        return {'status':'ready','aiReview':view}
    monkeypatch.setattr(r,'analyze',analyze)
    monkeypatch.setattr(ai,'_cached',lambda p:pytest.fail('Inference cache must not be read'))
    monkeypatch.setattr(ai,'evaluate_many',lambda *a,**kw:pytest.fail('No paid batch runner'))
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a:pytest.fail('No inference'))
    output=tmp_path/'result.json'
    argv=['evaluate','--only-remodeling','--batch-size','2','--workers','1','--max-requests','1','--output',str(output)]
    if dry_run: argv.append('--dry-run')
    monkeypatch.setattr(sys,'argv',argv)
    cli.main()
    result=json.loads(output.read_text())
    assert result['requests']==result['paidCalls']==0
    assert result['processed']==5 and result['unprocessed']==0
    assert seen==['0','1','2','3','4']
