"""Execute the shared proposals once in a fresh isolated replica. Refuse stale observations."""
import argparse
import json
from pathlib import Path

from abilities import plugin
from after_sales import Session, SKUS, targets, check_static
from diagnosis import ARMS, E, OUT, ROOT, by_ticket, parse, put, read, rules, sha, rows
from reconcile import complete, events, safe_fields
from store import shop

RESULT=OUT/'settlement.json'
# No model output becomes a command, a product identifier or an executable quantity.
RESTORE={'lines':'restore_lines','order':'restore_order'}
SOURCES={'solo_a':'triage/last.json',**{arm:'triage/resumed/'+arm+'.json' for arm in ARMS if arm!='solo_a'}}

def approvals():
    protocol=read('triage/protocol.json')
    plans={}
    for arm in ARMS:
        panel=protocol['panels'][arm[-1]]
        visible=panel['visible']
        meta=read(SOURCES[arm])
        assert meta['terminal']=='completed' and not meta['failure']
        ticket_text='\n'.join(k+' '+v for k,v in meta['decisions'].items())
        assert sha(ticket_text.encode())==meta['response_sha256']
        decisions=parse(ticket_text,panel['ids'])
        # A disagreement is held, never resolved by taking a majority.
        if decisions!=rules(visible):raise ValueError('Conflicting recommendation: '+arm)
        checks=rows(visible['files']['checks.tsv'])
        access=by_ticket(visible,meta['reads']) if arm.startswith('solo') else None
        for ticket,decision in decisions.items():
            issue,action,need=decision.split()
            if action not in RESTORE:continue
            assert need=='none' and checks[ticket]==['1','未发货']
            if access is not None:assert set(access[ticket])=={'events.tsv','checks.tsv'}
            key=panel['ids'][ticket]
            entry=plans.setdefault(key,dict(action=action,votes={}))
            assert entry['action']==action
            entry['votes'][arm]=ticket
    if any(len(v['votes'])!=len(ARMS) for v in plans.values()):raise ValueError('Incomplete recommendation')
    return plans

def gate(action,original,log,now,latest):
    if original!=now:return 'state_changed'
    if log!=latest:return 'history_changed'
    if action not in RESTORE or now['status']!='cancelled' or now['refunds']:return 'invalid_operation'
    if set(now['lines'])!=set(SKUS[:2]):return 'order_changed'
    if not any(x['debit'] for x in now['lines'].values()):return 'nothing_left'
    if now['flag']!=(action=='order'):return 'wrong_path'
    for sku,qty in targets('normal').items():
        item=now['products'][sku]
        units=now['lines'].get(sku,{}).get('debit') or 0
        if not item['manage'] or item['held'] or item['reservation_row'] or units<0 or item['qty']+units!=qty:
            return 'quantity_conflict'
        if sku not in SKUS[:2]:continue
        last=qty
        for event in latest[sku]:
            if (event['source'] not in ('order','order_restore') or event['source_ref']!=str(now['id'])
                or int(event['old_value'])!=last or event['sku']!=sku):return 'unverified_change'
            last=int(event['new_value'])
        if last!=item['qty']:return 'history_incomplete'
    return 'dispatch'

def run():
    proposals=approvals()
    previous=read('reconcile.json')
    goal=targets('normal')
    results={}
    with shop() as w:
        w.cmd('wp','config','set','WP_MEMORY_LIMIT','256M','--type=constant')
        plugin(w)
        s=Session(w,'hpos')
        initial=events(w)
        assert initial==previous['checkpoint']
        def fresh():
            state=s.get(goal)
            all_events=events(w)
            assert all(all_events[k][:len(v)]==v for k,v in initial.items())
            return state,{k:all_events[k][len(v):] for k,v in initial.items()}
        for key,plan in proposals.items():
            action=plan['action']
            s.one(key)
            snapshot,log=fresh()
            link=previous['rows'][key]
            assert (snapshot,log)==(link['before'],link['changes'])
            assert gate('order' if action=='lines' else 'lines',snapshot,log,snapshot,log)=='wrong_path'
            w.snapshot('ready')
            tests={}
            # Read again after an intervening import, including a change back to the original value.
            for name,writes in [('changed',[6]),('roundtrip',[6,snapshot['products']['RAIL-A']['qty']]),('fresh',[])]:
                w.restore('ready')
                for n in writes:
                    r=w.load('SKU,Stock\nRAIL-A,'+str(n)+'\n')
                    assert r['counts']['updated']==1 and not r['counts']['failed']
                current,latest=fresh()
                route=gate(action,snapshot,log,current,latest)
                if route=='dispatch':s.invoke(RESTORE[action])
                after,observations=fresh()
                assert route=={'changed':'state_changed','roundtrip':'history_changed','fresh':'dispatch'}[name]
                check_static(s.seed,after)
                assert safe_fields(current)==safe_fields(after)
                if route=='dispatch':
                    assert complete(after,goal) and after==link['attempts'][RESTORE[action]]['after']
                    assert gate(action,snapshot,log,after,observations)=='state_changed'
                    assert fresh()==(after,observations)
                else:
                    assert (current,latest)==(after,observations)
                tests[name]=dict(writes=writes,route=route,before=current,changes=latest,after=after,observed=observations)
                print(key,name,route,[x['qty'] for x in after['products'].values()],flush=True)
            results[key]=dict(plan=plan,tests=tests)
    return dict(environment=w.receipt,code=sha(Path(__file__).read_bytes()),
                plans={name:sha((E/path).read_bytes()) for name,path in SOURCES.items()},results=results)

if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['save','recheck'])
    args=p.parse_args()
    data=run()
    if args.mode=='save':put(RESULT,data)
    else:
        old=json.loads(RESULT.read_bytes())
        for r in [data,old]:del r['environment']['network']
        assert data==old
        print('All decisions, refusals and final store states verified.')
