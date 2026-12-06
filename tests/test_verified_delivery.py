"""Zero-token checks for the four single-core delivery mechanisms."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from solo.ledger import Ledger
from solo.runtime import Engine
from solo.sandbox import unpack
from .support import Fixture, answer, call, result
from .test_delivery import event, wait


def project(tmp_path):
    source=tmp_path/'source'; source.mkdir()
    ledger=Ledger(tmp_path/'state')
    ledger.settings({**ledger.settings(),'workspace':str(source)})
    return ledger,source


@pytest.mark.parametrize('correct',[False,True])
def test_frozen_behavior_rejects_fake_self_test_and_blocks_test_mutation(tmp_path,correct):
    db,source=project(tmp_path)
    tests=source/'tests';tests.mkdir()
    protected=tests/'test_truth.py';protected.write_text('raise AssertionError("original")\n',encoding='utf-8')
    candidate=('import json\nimport sys\nvalue=json.load(sys.stdin)\nprint(json.dumps(value["n"]*2))\n'
               if correct else 'print(0)\n')
    checks=dict(files=[dict(path='app.py')],behavior=dict(entry='app.py',cases={
        'double':dict(input={'n':7},expected=14),'negative':dict(input={'n':-3},expected=-6)}))

    def first(messages,tools):
        prompt=json.dumps(messages,ensure_ascii=False)
        assert 'negative' not in prompt and 'double' not in prompt
        return [call('bypass','edit_patch',path='tests/test_truth.py',operation='replace',old='original',new='faked'),
                call('app','edit_patch',path='app.py',operation='create',old='',new=candidate),
                call('selftest','bash',script="printf 'print(999)\\n' > app.py; printf 'import unittest\\nclass Fake(unittest.TestCase):\\n    def test_always(self): pass\\n' > tests/test_truth.py; python -m unittest discover -s tests")]

    def finish(messages,tools):
        assert not result(messages,'bypass')['ok']
        assert result(messages,'selftest')['result']['exit_code']==0
        assert result(messages,'selftest')['result']['writes_discarded']
        return [answer('模型声称自测通过')]

    engine=Engine(db,Fixture(first,finish));turn=engine.submit('提交 JSON CLI 和证明',{},delivery=checks)
    record=wait(engine,turn);receipt=event(record,'trace.run_result')['payload']['delivery']
    assert (receipt['status']=='pass') is correct
    assert receipt['verification_scope']=='declared_artifacts_and_independent_behavior'
    assert {row['status'] for row in receipt['behavior']['cases']}=={'pass' if correct else 'wrong_result'}
    assert all(e['payload'].get('call')!='bypass' for e in record['events'] if e['kind']=='trace.tool_dispatch')
    assert db.file(turn,'app.py')==(candidate.encode() if correct else None)
    assert not (source/'app.py').exists() and 'original' in protected.read_text('utf-8')
    assert not list((db.root/'staging').iterdir())


def test_git_real_diffs_version_previews_rollback_and_old_delivery(tmp_path):
    db,source=project(tmp_path)
    path='项目.md';(source/path).write_bytes(b'initial\n')
    def edit(ident,old,new):return call(ident,'edit_patch',path=path,operation='replace',old=old,new=new)
    model=Fixture([edit('one','initial','checkpoint 1')],[answer('v1')],
                  [edit('two','checkpoint 1','checkpoint 2')],[answer('v2')],
                  [call('read','read_range',path=path,start_line=1,line_count=10)],
                  lambda messages,tools: [answer(result(messages,'read')['result']['text'])])
    engine=Engine(db,model)
    first=engine.submit('第一版',{});assert wait(engine,first)['turn']['state']=='completed'
    second=engine.submit('第二版',{});assert wait(engine,second)['turn']['state']=='completed'
    workspace,chat,before,after,changes,token,_=db.version(second)
    assert before==db.version(first)[3] and token==second
    assert changes==[dict(path=path,change='modified')]
    diff=engine.git.show(workspace,chat,before,after,path,'diff','modified')['text']
    assert '@@ -1 +1 @@' in diff and '-checkpoint 1\n+checkpoint 2' in diff
    assert engine.git.show(workspace,chat,before,after,path,'before','modified')['text']=='checkpoint 1\n'
    assert engine.git.show(workspace,chat,before,after,path,'after','modified')['text']=='checkpoint 2\n'
    with pytest.raises(ValueError,match='变化'):engine.rollback(first,db.version(first)[3])
    assert engine.rollback(second,after)==before
    with pytest.raises(ValueError,match='变化'):engine.rollback(second,after)
    assert (source/path).read_bytes()==b'initial\n'
    assert db.file(second,path)==b'checkpoint 2\n'
    third=engine.submit('读当前工作副本',{});assert wait(engine,third)['turn']['reply']=='checkpoint 1'
    assert unpack(db.previous_snapshot(workspace,chat))[path]==b'checkpoint 1\n'


@pytest.mark.parametrize('same',[True,False])
def test_repair_guard_stops_repeat_or_budget_without_another_model_call(tmp_path,same):
    db=Ledger(tmp_path)
    def bad(i):return call(f'bad{i}','read_range',path='../denied'+('' if same else str(i)),start_line=1,line_count=1)
    should_not_run=call('forbidden_tail','edit_patch',path='not.txt',operation='create',old='',new='never')
    steps=([[bad(1),bad(2),bad(3),should_not_run]] if same else
           [[bad(i) for i in range(4)],[bad(i) for i in range(4,8)],[bad(i) for i in range(8,12)]+[should_not_run]])
    model=Fixture(*steps);engine=Engine(db,model)
    ident=engine.submit('故障注入',{});record=wait(engine,ident)
    stop=event(record,'trace.stop_diagnosis')['payload']
    assert stop['stop_reason']==('repeated_tool_errors' if same else 'repair_attempt_budget')
    assert stop['repair_failures']==(3 if same else 12) and not stop['semantic_progress_verified']
    assert len(model.requests)==len(steps) and not db.blob(ident)
    assert not any(e['payload'].get('call')=='forbidden_tail' for e in record['events'])


class CrashBox:
    """Isolate crash seams from Docker startup/cleanup; count physical writes outside SQLite."""
    marker=None
    def __init__(self,settings,owner,ident,stop,seed):self.files=dict(seed);self.ready=True
    def export(self):return dict(self.files)
    def close(self):self.ready=False
    def fs(self,action,args):
        assert action=='edit_patch'
        with self.marker.open('ab') as out:out.write(b'written\n')
        data=self.files[args['path']]=args['new'].encode()
        from hashlib import sha256
        return dict(path=args['path'],sha256=sha256(data).hexdigest())


def kill_at(root,phase):
    script='''
import os,sys
from pathlib import Path
from solo.ledger import Ledger
from solo.runtime import Engine
from tests.support import call,Fixture
from tests.test_verified_delivery import CrashBox
root,phase=sys.argv[1:]
CrashBox.marker=Path(root)/'writes.txt'
class CrashLedger(Ledger):
    def effect(self,turn,call,tool,state,detail=None,**kwargs):
        super().effect(turn,call,tool,state,detail,**kwargs)
        if state==phase:os._exit(71)
model=Fixture([call('write','edit_patch',path='safe.txt',operation='create',old='',new='once')],
              lambda *_: os._exit(71))
engine=Engine(CrashLedger(Path(root)/'state'),model,sandbox=CrashBox)
engine.submit('不可重复写',{})
engine.worker.join(20)
'''
    child=subprocess.run([sys.executable,'-B','-c',script,str(root),phase],cwd=Path(__file__).resolve().parents[1],
                         capture_output=True,timeout=25,text=True)
    assert child.returncode==71,(child.stdout,child.stderr)


@pytest.mark.parametrize('phase,state,recoverable',[
    ('prepared','not_started',True),('dispatched','unknown',False),
    ('completed','completed',False),('after_checkpoint','completed',True),
])
def test_process_crash_wal_recovery_resumes_only_proven_boundary(tmp_path,phase,state,recoverable):
    kill_at(tmp_path,phase)
    db=Ledger(tmp_path/'state');ident=db.turns()[0]['id']
    assert db.turns()[0]['state']=='interrupted'
    usage=db.usage()['reported']
    with db.db() as c:assert c.execute('SELECT state FROM effects WHERE turn=?',(ident,)).fetchone()==(state,)
    marker=tmp_path/'writes.txt'
    CrashBox.marker=marker
    prior=1 if phase in {'completed','after_checkpoint'} else 0
    assert (marker.read_bytes().count(b'written') if marker.exists() else 0)==prior
    def resume(messages,tools):
        if phase=='after_checkpoint':
            assert result(messages,'write')['ok']
            return [answer('按已落盘回执交付')]
        assert not any(item.get('call_id')=='write' for item in messages)
        return [call('new','edit_patch',path='safe.txt',operation='create',old='',new='once')]
    model=Fixture(resume,[answer('已从安全起点完成')]);engine=Engine(db,model,sandbox=CrashBox)
    assert model.requests==[]
    if not recoverable:
        with pytest.raises(ValueError,match='不能安全续跑'):engine.recover(ident)
        assert db.turns()[0]['state']=='interrupted' and model.requests==[] and not db.blob(ident)
    else:
        assert engine.recover(ident)==ident
        record=wait(engine,ident)
        assert record['turn']['state']=='completed' and db.file(ident,'safe.txt')==b'once'
        assert marker.read_bytes()==b'written\n'
        assert event(record,'trace.resume')['payload']['automatic'] is False
        assert db.usage()['reported']>usage
        if phase=='after_checkpoint':
            assert len(model.requests)==1
            assert len([e for e in record['events'] if e['kind']=='trace.tool_dispatch'])==1
        assert len([e for e in db.events(ident,0,public=True) if e['kind']=='done'])==1
