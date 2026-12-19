"""Replay native restore paths in a lab with a real history plugin. No model access here."""
import argparse
import json
from pathlib import Path

from abilities import plugin, PLUGIN
from history import VERSIONS
from after_sales import CASES, Session, SKUS, targets, quantities, compare, check_static
from store import ROOT, shop, sha

OUT=ROOT/'evidence/reconcile.json'
CANCELS=['normal','never_debited','before_line','after_first','after_both','interrupted_restore','manual']
ACTIONS=['restore_order','restore_lines']
QUERY=r"""
$events=[];
foreach (['RAIL-A','RAIL-B'] as $sku) {
    $ability=wp_get_ability('stock-alibi/get-product-history');
    if (!$ability) { throw new RuntimeException('History not available'); }
    $v=$ability->execute(['sku'=>$sku,'fields'=>['stock_quantity']]);
    if (is_wp_error($v) || $v['truncated'] || $v['returned']!==$v['total'] || count($v['events'])!==$v['total']) {
        throw new RuntimeException('Incomplete history');
    }
    $events[$sku]=[];
    foreach(array_reverse($v['events']) as $e) {
        $events[$sku][]=array_intersect_key($e,array_flip(['id','old_value','new_value','source','source_ref','sku']));
    }
}
echo 'HISTORY:'.json_encode($events,JSON_THROW_ON_ERROR)."\n";
"""

def events(w):
    return json.loads(w.cmd('wp','--user=1','eval',QUERY).split(b'HISTORY:')[1].splitlines()[0])

def safe_fields(view):
    # Only stock counters/notes may change. Do not change financial or order facts.
    items={k:{f:v[f] for f in ['id','ordered','total','returned']} for k,v in view['lines'].items()}
    return {k:view[k] for k in ['storage','wc','id','status','total','refunds']}|dict(items=items)

def complete(view,goal):
    return (not compare(view,goal) and not view['flag'] and
            all(not l['debit'] for l in view['lines'].values()) and view['status']=='cancelled')

def run():
    source=json.loads(CASES.read_bytes())['shops']['11.4.1-hpos']
    goal=targets('normal')
    rows={}
    with shop() as w:
        w.cmd('wp','config','set','WP_MEMORY_LIMIT','256M','--type=constant')
        plugin(w)
        s=Session(w,'hpos')
        checkpoint=events(w)
        assert s.get()==s.seed
        for name in CANCELS:
            parent='after_both' if name=='manual' else name
            result=s.one(parent)
            before=result['steps'][-1]['view']
            original=source['rows'][parent]['steps'][-1]['view']
            assert quantities(before)==quantities(original) and before['flag']==original['flag']
            assert before['lines']==original['lines'] and before['status']==original['status']
            manual=None
            if name=='manual':
                manual=w.load('SKU,Stock\nRAIL-A,5\n')
                assert manual['counts']['updated']==1 and manual['counts']['failed']==0
                before=s.get(goal)
                assert quantities(before)==[5,2,7]
            log=events(w)
            assert s.get(goal)==before
            changes={}
            for sku,seed in checkpoint.items():
                assert log[sku][:len(seed)]==seed
                changes[sku]=log[sku][len(seed):]
            w.snapshot('incident')
            attempts={}
            for op in ACTIONS:
                w.restore('incident')
                assert s.get(goal)==before and events(w)==log
                states=[]
                for i in range(2):
                    s.invoke(op)
                    state=s.get(goal)
                    check_static(s.seed,state)
                    assert safe_fields(state)==safe_fields(before)
                    states.append(state)
                attempts[op]=dict(after=states[0],repeat=states[1],stable=states[0]==states[1],
                    balanced=not compare(states[0],goal),closed=all(complete(v,goal) for v in states))
            rows[name]=dict(parent=parent,before=before,manual=manual,changes=changes,attempts=attempts)
            print(name,changes,[(op,quantities(v['after']),v['closed'],v['stable']) for op,v in attempts.items()],flush=True)
    return dict(environment=w.receipt,plugin=VERSIONS[PLUGIN],source=sha(CASES.read_bytes()),checkpoint=checkpoint,
                code=sha(Path(__file__).read_bytes()),rows=rows)

if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['preview','save','recheck'])
    mode=p.parse_args().mode
    result=run()
    if mode=='recheck':
        saved=json.loads(OUT.read_bytes())
        for d in (saved,result):del d['environment']['network']
        assert json.loads(json.dumps(result))==saved
        print('All plugin, money, quantity, stock marker and cart observations agree')
    else:
        path=OUT if mode=='save' else ROOT/'.local/tmp/reconcile.json'
        with path.open('x' if mode=='save' else 'w',encoding='utf8',newline='\n') as f:
            json.dump(result,f,indent=2)
            f.write('\n')
