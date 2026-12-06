import hashlib
import json
import threading
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from solo.delivery import freeze_delivery
from solo.export_trace import classify_turn, eval_trace, read_turn
from solo.ledger import Ledger
from solo.runtime import Engine
from .support import Fixture, answer, call, result, web


def checks(path='release.md',text='独立回放：9/9'):
    return dict(files=[dict(path=path,contains=[text])])


def event(record,kind):
    return next(e for e in record['events'] if e['kind']==kind)


def wait(engine,ident):
    engine.worker.join(25);assert not engine.worker.is_alive()
    return read_turn(engine.db.path,ident)


def test_delivery_contract_is_prewritten_and_checks_real_downloadable_file(tmp_path):
    note='## 发布说明\n\n独立回放：9/9\n'
    db=Ledger(tmp_path)
    def first(messages,tools):
        turn=db.active_turn()['id']
        with db.db() as c:  # Independent connection: the prewrite must already be committed.
            fields=c.execute("SELECT payload FROM events WHERE turn=? AND kind='trace.run_start'",(turn,)).fetchone()
        contract=json.loads(fields[0])['delivery']
        assert contract['version']==1 and contract['files']==checks()['files']
        assert 'release.md' in messages[-1]['content']
        return [call('file','edit_patch',path='release.md',operation='create',old='',new=note)]
    def finish(messages,tools):
        assert result(messages,'file')['ok']
        return [answer('已写发布说明')]
    engine=Engine(db,Fixture(first,finish))
    turn=engine.submit('根据收据撰写发布说明',{},delivery=checks())
    record=wait(engine,turn)
    start=event(record,'trace.run_start');end=event(record,'trace.run_result')['payload'];delivery=end['delivery']
    assert start['seq']<event(record,'trace.model_start')['seq']<event(record,'trace.tool_dispatch')['seq']
    assert delivery['status']=='pass' and delivery['contract_id']==start['payload']['delivery']['id']
    assert delivery['checks'][0]['sha256']==hashlib.sha256(note.encode()).hexdigest()
    assert db.file(turn,'release.md')==note.encode()
    assert classify_turn(record)['terminal']['eval_status'] is None  # File receipt is not a formal EvalHarness score.


def test_http_submit_missing_required_artifact_exports_only_normalized_evidence(tmp_path):
    with web(tmp_path,Fixture([answer('自报已交付')])) as (url,engine):
        http=build_opener(ProxyHandler({}))
        with http.open(url+'/api/state',timeout=5) as response:csrf=json.load(response)['csrf']
        data=dict(text='私有任务',files=[],delivery=checks('private.md','private-target'))
        req=Request(url+'/api/turns',json.dumps(data).encode(),headers={'Origin':url,'X-Solo-CSRF':csrf,'Content-Type':'application/json'})
        with http.open(req,timeout=5) as response:
            assert response.status==201;ident=json.load(response)['id']
        record=wait(engine,ident)
        assert record['turn']['state']=='failed' and not record['turn']['has_artifact'] and not record['turn']['reply']
        receipt=event(record,'trace.run_result')['payload']['delivery']
        assert receipt['failure_code']=='missing_artifact'
        safe=eval_trace(record,'release-note','delivery')
        assert b'private' not in safe and [json.loads(l)['code'] for l in safe.splitlines()[1:]]==['missing_artifact','AGENT_FAIL']


def test_wrong_text_is_verified_against_candidate_not_the_assistant_reply(tmp_path):
    db=Ledger(tmp_path);model=Fixture([call('f','edit_patch',path='release.md',operation='create',old='',new='# missing evidence')],
                                    [answer('独立回放：9/9')])
    engine=Engine(db,model);ident=engine.submit('根据收据撰写发布说明',{},delivery=checks())
    record=wait(engine,ident);receipt=event(record,'trace.run_result')['payload']['delivery']
    assert receipt['failure_code']=='delivery_content_mismatch' and receipt['checks'][0]['missing_text_checks']==[1]
    assert not record['turn']['has_artifact'] and not record['turn']['has_snapshot']


@pytest.mark.parametrize('explicit',[False,True])
def test_insert_does_not_silently_rewrite_or_use_stale_contract(tmp_path,explicit):
    started=threading.Event();go=threading.Event()
    def first(messages,tools):
        started.set();assert go.wait(8);return [answer('旧回复')]
    def resume(messages,tools):
        joined='\n'.join(m['content'] for m in messages if m.get('role')=='user' and isinstance(m['content'],str))
        assert 'old.md' not in joined and '改为新交付物' in joined
        return [answer('没有交付文件')]
    db=Ledger(tmp_path);engine=Engine(db,Fixture(first,resume))
    turn=engine.submit('写发布说明',{},delivery=checks('old.md'))
    assert started.wait(5)
    try:assert engine.control(turn,'insert','改为新交付物',delivery=checks('new.md') if explicit else None)
    finally:go.set()
    record=wait(engine,turn);original=event(record,'trace.run_start')['payload']['delivery']
    assert original['version']==1 and original['files'][0]['path']=='old.md'
    end=event(record,'trace.run_result')['payload']['delivery']
    if explicit:
        revision=event(record,'trace.delivery_revision')['payload']
        assert revision['prior']==original['id'] and revision['contract']['version']==2
        assert end['contract_id']==revision['contract']['id'] and end['failure_code']=='missing_artifact'
    else:
        assert end['status']=='unverified' and end['reason']=='requirements_changed' and record['turn']['state']=='completed'
        assert classify_turn(record)['route']=='local_review'


def test_invalid_manifest_is_rejected_before_prewriting_run(tmp_path):
    db=Ledger(tmp_path);model=Fixture();engine=Engine(db,model)
    with pytest.raises(ValueError,match='相对文件路径'):
        engine.submit('无效契约',{},delivery=checks('../private.md'))
    assert db.turns()==[] and model.requests==[]
    assert freeze_delivery(checks(),1)['id']!=freeze_delivery(checks(),2)['id']
