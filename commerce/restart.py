"""Crash a lab writer, reopen Solo's native Ledger, then check WooCommerce before any new write."""
import argparse
from contextlib import closing
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from abilities import plugin
from after_sales import Session, SKUS, check_static, quantities, targets
from diagnosis import OUT, ROOT, put, read, sha
from reconcile import complete, events, safe_fields
from settle import RESTORE, approvals, gate
from store import shop

FILE = OUT/'restart.json'
SOLO = ROOT.parent
RUNS = ROOT/'.local/runs'
PHASES = ('prepared','dispatched','one_line','applied','recorded','checkpoint')
# Phase and extra imports are fault injection inputs, never inputs to the recovery decision.
TESTS = {'ready':('prepared',[]), 'edited_before_send':('prepared',[5]),
         'no_store_call':('dispatched',[]), 'edited_after_dispatch':('dispatched',[5]),
         'one_line':('one_line',[]), 'no_receipt':('applied',[]),
         'back_to_same':('applied',[6,5]), 'receipt_only':('recorded',[]),
         'with_checkpoint':('checkpoint',[])}
TOOL = 'restore_lines'
FIRST = r"""
add_filter('pre_wp_mail','__return_true');
add_action('woocommerce_restore_order_item_stock',static function(){
    echo "RESTORED_FIRST\n";
    exit;
},99,0);
wc_increase_stock_levels((int)file_get_contents('php://stdin'));
"""


def native():
    if str(SOLO) not in sys.path:
        sys.path.insert(0,str(SOLO))
    from solo.ledger import Ledger
    from solo.export_trace import read_turn
    return Ledger,read_turn


def digest(obj):
    return sha(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())


def attempt(db,turn,call,s,intent,phase=None):
    def stop(at):
        if phase == at:
            # The entire worker exits. No exception handler or Ledger.finish runs.
            os._exit(40+PHASES.index(at))
    db.event(turn,'trace.tool_start',dict(call=call,tool=TOOL))
    db.effect(turn,call,TOOL,'prepared',intent)
    stop('prepared')
    db.effect(turn,call,TOOL,'dispatched',intent)
    stop('dispatched')
    if phase == 'one_line':
        out=s.w.cmd('wp','--user=1','eval',FIRST,data=str(s.order).encode())
        assert out.splitlines().count(b'RESTORED_FIRST')==1
        stop('one_line')
    receipt=s.invoke(TOOL)
    stop('applied')
    db.effect(turn,call,TOOL,'completed',dict(output_sha256=digest(receipt)))
    db.event(turn,'trace.tool_result',dict(call=call,tool=TOOL,receipt_output_sha256=digest(receipt)))
    stop('recorded')
    if phase=='checkpoint':
        db.save_recovery(turn,dict(head=None,step=1,seen=[call],intent=intent),None,None,None)
        stop('checkpoint')


def worker(folder,turn,s,intent,phase,state,history,baseline):
    ledger,_=native()
    db=ledger(folder)
    db.start(turn,'Isolated order restoration',[],db.settings(),trace=dict(schema='commerce-ledger-v1'))
    # Keep the approved state in the permanent event stream. Solo removes the transient
    # checkpoint at finish, and refuses to resume unknown effects.
    db.event(turn,'commerce.approved',dict(shop=s.w.name,intent=intent,baseline=baseline,
                                           before=state,changes=history))
    db.save_recovery(turn,dict(head=None,step=0,seen=[],intent=intent),None,None,None)
    attempt(db,turn,'initial',s,intent,phase)
    raise RuntimeError('Expected the isolated writer to exit')


def decision(resumed,effect,before,known,now,changes):
    """Use only the approved pre-write state and the live readback, never the reference outcome."""
    if safe_fields(now)!=safe_fields(before) or set(known)!=set(changes) or set(known)!=set(SKUS[:2]):
        return 'review_change'
    if any(e['source']=='import' for history in changes.values() for e in history):
        return 'review_import'
    if complete(now,targets('normal')):
        for sku,old in known.items():
            log=changes[sku]
            if len(log)!=len(old)+1 or log[:-1]!=old:
                return 'review_change'
            last=log[-1]
            start=before['products'][sku]['qty']
            finish=now['products'][sku]['qty']
            if (last['source']!='order_restore' or last['sku']!=sku or last['source_ref']!=str(now['id'])
                or int(last['old_value'])!=start or int(last['new_value'])!=finish
                or finish-start!=before['lines'][sku]['debit']):
                return 'review_change'
        return 'verified_done'
    if (now,changes)!=(before,known):
        return 'review_change'
    if not resumed or effect!='not_started':
        return 'review_dispatch'
    if gate('lines',before,known,now,changes)!='dispatch':
        return 'review_gate'
    return 'new_call'


def compact(view,changes):
    return dict(qty=quantities(view),debit=[view['lines'][k]['debit'] for k in SKUS[:2]],
                flag=view['flag'],cart={k:[[c['request'],c['added']] for c in v['cart']]
                                       for k,v in view['products'].items()},
                view_sha256=digest(view),changes=changes)


def trace_result(path,turn):
    _,read_turn=native()
    record=read_turn(path,turn)
    assert not record['usage'] and not record['refs']
    link=record['links']['effects']
    assert link['state_event_mismatch']==link['receipt_mismatch']==0
    timeline=[]
    for e in record['events']:
        data=e['payload']
        if e['kind'] in ('trace.effect','trace.effect_reconciled'):
            timeline.append([data['call'],data['state']])
        elif e['kind']=='trace.resume':
            assert not data['automatic']
            timeline.append(['resume',data['checkpoint_step']])
    return dict(terminal=record['turn']['state'],timeline=timeline,
                effects={e['call']:e['state'] for e in record['effects']},
                dispatches=[e['payload']['call'] for e in record['events'] if e['kind']=='trace.tool_dispatch'],
                matched=link['receipt_matched'])


def approval(record,shop,order):
    saved=[e['payload'] for e in record['events'] if e['kind']=='commerce.approved']
    if len(saved)!=1:
        raise ValueError('Missing or ambiguous pre-write record')
    saved=saved[0]
    before,known=saved['before'],saved['changes']
    intent=dict(order=order,action=TOOL,snapshot=digest([before,known]))
    first=[e['payload']['detail'] for e in record['events'] if e['kind']=='trace.effect'
           and e['payload']['call']=='initial' and e['payload']['state']=='prepared']
    if (saved['shop']!=shop or before['id']!=order or saved['intent']!=intent
            or first!=[intent] or gate('lines',before,known,before,known)!='dispatch'):
        raise ValueError('Unverified pre-write record')
    return saved


def observe(s,baseline,before):
    view=s.get(targets('normal'))
    check_static(s.seed,view)
    assert safe_fields(view)==safe_fields(before)
    log=events(s.w)
    assert set(log)==set(baseline) and all(log[k][:len(v)]==v for k,v in baseline.items())
    return view,{k:log[k][len(v):] for k,v in baseline.items()}


def recover(folder,turn,s):
    """Fresh process. The parent passes a test-store session, not the approval, exit point or expected outcome."""
    def exclude_archive(event,args):
        if event=='open' and isinstance(args[0],(str,bytes)):
            if (ROOT/'evidence') in Path(os.fsdecode(args[0])).absolute().parents:
                raise PermissionError('Recovery must not read prior experiment outputs')
    sys.addaudithook(exclude_archive)
    ledger,read_turn=native()
    db=ledger(folder)
    recovered=read_turn(db.path,turn)
    assert recovered['turn']['state']=='interrupted' and len(recovered['effects'])==1
    saved=approval(recovered,s.w.name,s.order)
    intent,baseline,state,history=[saved[k] for k in ('intent','baseline','before','changes')]
    effect=recovered['effects'][0]['state']
    try:
        _,_,_,data,*_=db.begin_recovery(turn)
    except ValueError as err:
        if '未知/未检查点副作用' not in str(err):
            raise
        resumed=False
    else:
        assert data['seen']==['initial'] and data['intent']==intent
        resumed=True
    now,log=observe(s,baseline,state)
    route=decision(resumed,effect,state,history,now,log)
    if route=='new_call':
        attempt(db,turn,'rechecked',s,intent)
    end,latest=observe(s,baseline,state)
    if route!='new_call':
        assert (now,log)==(end,latest)
    if route in ('new_call','verified_done'):
        assert decision(False,'unknown',state,history,end,latest)=='verified_done'
    if resumed:
        db.finish(turn,'completed' if route in ('new_call','verified_done') else 'stopped',message=route)
    put(folder/'resolution.json',dict(snapshot=intent['snapshot'],effect=effect,resumed=resumed,route=route,
                                     before=compact(now,log),after=compact(end,latest)))


def run_child(fn,args,exitcode):
    proc=multiprocessing.get_context('spawn').Process(target=fn,args=args)
    proc.start()
    proc.join(120)
    if proc.is_alive():
        proc.terminate()
        proc.join()
        raise TimeoutError('Lab process did not exit')
    if proc.exitcode!=exitcode:
        raise RuntimeError((fn.__name__,proc.exitcode,exitcode))
    return proc.exitcode


def experiment():
    plan=approvals()['after_both']
    assert RESTORE[plan['action']]==TOOL
    original=read('triage/settlement.json')['results']['after_both']
    assert plan==original['plan']
    ref=original['tests']['fresh']
    RUNS.mkdir(parents=True,exist_ok=True)
    root=Path(tempfile.mkdtemp(prefix='restart-',dir=RUNS))
    goal=targets('normal')
    results={}
    with shop() as w:
        w.cmd('wp','config','set','WP_MEMORY_LIMIT','256M','--type=constant')
        plugin(w)
        s=Session(w,'hpos')
        checkpoint=events(w)
        s.one('after_both')
        w.snapshot('ready')
        intent=dict(order=s.order,action=TOOL,snapshot=digest([ref['before'],ref['changes']]))
        for name,(phase,writes) in TESTS.items():
            w.restore('ready')
            state,history=observe(s,checkpoint,ref['before'])
            assert gate('lines',ref['before'],ref['changes'],state,history)=='dispatch'
            turn=sha(name.encode())[:32]
            folder=root/turn
            stopped=run_child(worker,(folder,turn,s,intent,phase,state,history,checkpoint),40+PHASES.index(phase))
            del state,history
            file=folder/'solo.sqlite3'
            with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True)) as c:
                raw=c.execute('SELECT t.state,e.state,r.watermark FROM turns t JOIN effects e ON e.turn=t.id '
                              'JOIN recoveries r ON r.turn=t.id WHERE t.id=?',(turn,)).fetchall()
            assert len(raw)==1 and raw[0][0]=='running'
            for count in writes:
                r=w.load(f'SKU,Stock\nRAIL-A,{count}\n')
                assert r['counts']['updated']==1 and r['counts']['failed']==0
            run_child(recover,(folder,turn,s),0)
            recovery=json.loads((folder/'resolution.json').read_bytes())
            assert recovery['snapshot']==intent['snapshot']
            route=recovery['route']
            end,latest=observe(s,checkpoint,ref['before'])
            assert recovery['after']==compact(end,latest)
            if route in ('new_call','verified_done'):
                assert (end,latest)==(ref['after'],ref['observed']) and complete(end,goal)
            trace=trace_result(file,turn)
            results[name]=dict(phase=phase,exit=stopped,imports=writes,persisted=raw[0][1],
                               watermark=raw[0][2],**recovery,trace=trace)
            print(name,recovery['effect'],recovery['resumed'],recovery['before']['qty'],route,quantities(end),flush=True)
    return dict(environment=w.receipt,folder=root.name,code=sha(Path(__file__).read_bytes()),
                upstream={name:sha((SOLO/'solo'/name).read_bytes()) for name in ('ledger.py','export_trace.py')},
                settlement=sha((OUT/'settlement.json').read_bytes()),intent=intent,results=results)


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['save','recheck'])
    mode=parser.parse_args().mode
    if mode=='save' and FILE.exists():
        raise FileExistsError(FILE)
    result=experiment()
    if mode=='save':
        put(FILE,result)
    else:
        archive=read('triage/restart.json')
        for v in (result,archive):
            assert v['environment']['cleanup']
            # The public checkout uses the adjacent Solo package. Preserve both sets
            # of source hashes in the log, compare all business and ledger fields.
            print('Source:', v['code'], v['upstream'])
            del v['environment']['network'],v['folder'],v['code'],v['upstream']
        assert result==archive
        print('All exits, effects, recovery decisions, stock and cart results verified')
