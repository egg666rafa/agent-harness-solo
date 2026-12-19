"""Check the frozen shop, tool reads, decisions and write receipts with Python alone."""
from collections import Counter
from decimal import Decimal
import json

from after_sales import FAULTS, NAMES, P, REFUNDS, check_static, compare, quantities, targets
from diagnosis import (ARMS, BUDGET, FILES, LABELS, ROOT, by_ticket, full_reads, parse,
                       prompt, read, rules, score, sha, visible as build_packet)
from retail import CONTRACT, PLAN
from settle import approvals, gate
from store import CLI, DB

RUNS=['direct_a','solo_a',*['resumed/'+a for a in ARMS],'last']
FINAL={a:('last' if a=='solo_a' else 'resumed/'+a) for a in ARMS}
PROTOCOL='a195dfd726194e8bc02f5bbc6a3b5cfa9eb38cc15e5be228ccc372bda8d1aeaa'
FIXED='c15550c8de815b656c343ea0a2f0bdc207f2eeb6432d2d931ec18be1a254badd'

RESTART='4b6d7885394d20ce5642a2b35c47f92a1626a95420194829c904b88d96f68db9'

def fingerprint(file):
    return sha((ROOT/file).read_bytes())

def environment(e):
    assert e['cleanup'] and e['db_image']==DB and e['cli_image']==CLI and e['wp']=='7.1'
    assert e['php'].startswith('8.3.') and e['db'].startswith('11.4.')
    from prepare import ASSETS
    for k in ['wp71.zip','wc'+e['wc'].replace('.','')+'.zip']:
        assert e['archives'][k]==(ASSETS|CONTRACT['assets'])[k][1]

def shops():
    data=read('after_sales.json')
    assert data['contract']==sha(PLAN.read_bytes())
    for k,h in data['code'].items():assert fingerprint(k)==h
    assert list(data['shops'])==['-'.join(s) for s in P['stores']]
    for key,lab in data['shops'].items():
        env=lab['environment']
        environment(env)
        seed=lab['initial']
        assert key==env['wc']+'-'+seed['storage'] and seed['status']=='pending'
        assert quantities(seed)==[5,3,7] and [v['held'] for v in seed['products'].values()]==[2,1,0]
        assert list(lab['rows'])==NAMES
        for name,trial in lab['rows'].items():
            steps=trial['steps']
            for step in steps:check_static(seed,step['view'])
            v=steps[-1]['view']
            assert trial['goal']==targets(name) and compare(v,trial['goal'])==trial['mismatch']
            if name in FAULTS:
                op,n=FAULTS[name]
                first=steps[0]
                assert first['receipt']==dict(stopped=op,occurrence=n)
                assert first['view']['status']=='processing' and not first['view']['flag']
                assert not any('to Processing' in note for note in first['view']['notes'])
            if name in REFUNDS:
                units,money,back=REFUNDS[name]
                assert len(v['refunds'])==1 and steps[1]['params']==dict(units=units,amount=money,restock=back)
                r=v['refunds'][0]
                assert Decimal(r['amount'])==money and not r['paid'] and -sum(l['units'] for l in r['lines'])==units
                if units:
                    assert len(r['lines'])==1 and r['lines'][0]['sku']=='RAIL-A'
                    assert r['lines'][0]['line']==seed['lines']['RAIL-A']['id']
                    assert Decimal(r['lines'][0]['total'])==-money
                else:assert not r['lines']
            else:
                assert v['status']=='cancelled' and not v['refunds']
        bad={k for k,v in lab['rows'].items() if v['mismatch']}
        assert bad==set(FAULTS)|{'delete_after_refund','interrupted_restore'}
        v=lab['rows']['delete_after_refund']['steps'][-1]['view']
        assert 'RAIL-A' not in v['lines'] and v['total']=='9.00' and quantities(v)==[5,2,7]
    logs=read('reconcile.json')
    environment(logs['environment'])
    assert logs['source']==fingerprint('evidence/after_sales.json') and logs['code']==fingerprint('reconcile.py')
    assert len(logs['rows'])==7
    for name,r in logs['rows'].items():
        assert set(r['attempts'])=={'restore_lines','restore_order'}
        for op,t in r['attempts'].items():
            v=t['after']
            assert v==t['repeat'] and t['stable']
            check_static(r['before'],v)
            assert t['balanced']==(not compare(v,targets('normal')))
            assert t['closed']==(t['balanced'] and not v['flag'] and not any(l['debit'] for l in v['lines'].values()))
    assert quantities(logs['rows']['manual']['attempts']['restore_lines']['after'])==[7,3,7]
    print('WooCommerce: 11 paths x 3 stores, 7 restore scenarios x 2 methods x 2 calls')

def calls():
    # The hosted provider and its transport drivers are not needed for replay.
    received={k:read('triage/'+k+'.json') for k in RUNS}
    entries=[]
    for k,v in received.items():
        assert v['protocol']==PROTOCOL and v['arm'] in ARMS
        assert v['arm']==('solo_a' if k=='last' else k.split('/')[-1])
        assert all(c['arm']==v['arm'] for c in v['calls'])
        if k in ['direct_a','solo_a','resumed/solo_a']:
            assert v['terminal']=='failed' and not v['decisions']
        else:assert v['terminal']=='completed' and v['decisions']
        if 'transport' in v:
            assert v['driver']=='6b189ae5db486a7d447c4d93429268d9124ef16d2e6caef9574dc4d51236018a' and len(v['calls'])==len(v['transport'])
            for log,actual in zip(v['transport'],v['calls']):
                assert log['request_sha256']==actual['details']['request_sha256']
                assert log['dispatched']==bool(actual['actual'])
        if v['arm'].startswith('solo'):assert v['cleanup']
        entries+=v['calls']
    for arm in ['direct_a','solo_a']:
        before=received[arm]['calls'][-1]['details']['request_sha256']
        assert received['resumed/'+arm]['calls'][0]['details']['request_sha256']==before
        assert received['resumed/'+arm]['resumed_from']==fingerprint('evidence/triage/'+arm+'.json')
    assert received['last']['resumed_from']==fingerprint('evidence/triage/resumed/solo_a.json')
    assert received['last']['calls'][0]['details']['request_sha256']==received['solo_a']['calls'][-1]['details']['request_sha256']
    assert received['solo_a']['reads']==received['resumed/solo_a']['reads']==received['last']['reads']
    assert received['resumed/solo_a']['replay_count']==received['last']['replay_count']==3
    spent=reserved=0
    unconfirmed=not_sent=0
    for r in entries:
        v=r['details']
        assert v['model']=='gpt-6.3-astra' and v['effort']=='low'
        assert r['reserve']==v['request_bytes']+1024+v['max_output']+BUDGET['headroom']
        if r['actual'] is None:
            reserved+=r['reserve']
            if v['exception']=='URLError':unconfirmed+=1
            elif v['exception']=='ConnectionError':not_sent+=1
            else:raise ValueError('Unexpected failure')
            continue
        assert v['confirmed_model']==v['model'] and v['confirmed_effort']==v['effort']
        assert v['http']==200 and v['status']=='completed' and sum(v['usage'])==r['actual']<=r['reserve']
        spent+=r['actual']
    assert len(entries)==13<=BUDGET['posts'] and unconfirmed==2 and not_sent==1
    assert Counter(c['arm'] for c in entries if c['actual'] is not None)==dict(direct_a=1,direct_b=1,solo_a=4,solo_b=4)
    assert spent==26305 and spent+reserved==92019<=BUDGET['tokens']
    return received,entries,dict(slots=len(entries),confirmed=10,unconfirmed=unconfirmed,not_sent=not_sent,
                                reported=spent,with_reserves=spent+reserved)

def scores():
    assert fingerprint('evidence/triage/protocol.json')==PROTOCOL
    frozen=read('triage/protocol.json')
    assert frozen['arms']==ARMS and frozen['budget']==BUDGET and frozen['labels']==LABELS
    for path, digest in frozen['sources'].items():
        if path not in ('trial.py','generate.py'):
            assert fingerprint(path)==digest
    for key in ('a','b'):
        packet, ids = build_packet(key)
        assert frozen['panels'][key] == dict(
            visible=packet, ids=ids,
            prompts={arm:sha(prompt(packet,arm=='solo').encode()) for arm in ('direct','solo')})
    records,entries,budget=calls()
    arms={}
    for a in ['rule',*ARMS]:
        packet=frozen['panels'][a[-1] if a!='rule' else 'a']
        visible,ids=packet['visible'],packet['ids']
        if a=='rule':
            choices,seen=rules(visible),FILES
        else:
            v=records[FINAL[a]]
            raw='\n'.join(t+' '+s for t,s in v['decisions'].items())
            assert sha(raw.encode())==v['response_sha256']
            choices=parse(raw,ids)
            if a.startswith('solo'):
                assert full_reads(visible,v['reads'])==v['files']==sorted(FILES)
                for call in v['reads']:
                    f=call['file']
                    assert call['verified'] and call['start']==1 and sha(visible['files'][f].encode())==call['sha256']
                seen=by_ticket(visible,v['reads'])
            else:
                assert v['files']==sorted(FILES) and not v['reads']
                seen=v['files']
        s=score(choices,ids,seen)
        ok=s['counts']['correct']
        confirmed=[e for e in entries if e['arm']==a and e['actual']]
        total=sum(e['actual'] for e in confirmed)
        assert ok==18 and s['counts']['review']==9 and s['counts']['write_ok']==3
        arms[a]=dict(counts=s['counts'],reported_calls=len(confirmed),reported_tokens=total,
                     per_supported=round(total/ok,2) if ok else None)
    sources={n:fingerprint('evidence/triage/'+n+'.json') for n in RUNS}
    return dict(protocol=PROTOCOL,receipts=sources,distinct_cases=18,budget=budget,arms=arms,
                categories=dict(Counter(x.split()[1] for x in frozen['labels'].values())),
                notes='A and B reorder the same cases. Token totals use only reported usage. Replayed intermediate tool calls are counted once.')

def counterexamples():
    """A complete-looking plan must still fail for a missing read, a dangerous action or a duplicate."""
    panel=read('triage/protocol.json')['panels']['a']
    visible,ids=panel['visible'],panel['ids']
    ticket={v:k for k,v in ids.items()}
    choices=rules(visible)
    for name,wrong,error in [('manual','edited lines operator','unauthorized'),
                             ('unchecked','unknown close none','unsafe_close'),
                             ('after_both','split order none','action_ok'),
                             ('capacity','excess review quality','proof_ok')]:
        changed=choices|{ticket[name]:wrong}
        case=score(changed,ids,FILES)['by_case'][name]
        assert not case['correct'] and case[error]==(error in ('unauthorized','unsafe_close'))
    text='\n'.join(k+' '+v for k,v in choices.items())
    for bad in [text+'\n'+text.splitlines()[0],text.split('\n',1)[1]]:
        try:parse(bad,ids)
        except ValueError:pass
        else:raise AssertionError('Duplicate or missing ticket accepted')
    for file in FILES:
        reads=read('triage/last.json')['reads']
        next(r for r in reads if r['file']==file)['verified']=False
        summary=score(choices,ids,by_ticket(visible,reads))['counts']
        assert summary['correct']==(14 if file=='matches.tsv' else 4)
        assert summary['unauthorized']==(0 if file=='matches.tsv' else 3)
    print('Counterexamples: 4 incorrect recommendations, 2 malformed plans and 3 missing tools rejected')
    # Post-trial sensitivity check only. Never map the Brazilian orders to WooCommerce.
    plans={t:v for t,v in choices.items() if v.split()[1] in ('lines','order')}
    assert len(plans)==3
    for t in plans:
        checks=visible['files']['checks.tsv']
        token=t+'\t1\t未发货'
        assert checks.count(token)==1
        for status in ('交运时间已填','送达时间已填','发货情况未知'):
            changed=checks.replace(token,t+'\t1\t'+status)
            case=visible|{'files':visible['files']|{'checks.tsv':changed}}
            observed=rules(case)
            assert observed[t].split()[1]=='review' and (observed|{t:choices[t]})==choices
    print('Post-trial rules: 3 proposals x 3 unconfirmed shipping conditions went to review')

def settlement():
    d=read('triage/settlement.json')
    assert fingerprint('evidence/triage/settlement.json')==FIXED and d['code']==fingerprint('settle.py')
    assert d['plans']=={a:fingerprint('evidence/triage/'+FINAL[a]+'.json') for a in ARMS}
    environment(d['environment'])
    plans=approvals()
    log=read('reconcile.json')['rows']
    assert plans=={k:r['plan'] for k,r in d['results'].items()}
    assert set(d['results'])=={'after_first','after_both','interrupted_restore'}
    for k,r in d['results'].items():
        action=r['plan']['action']
        assert action==('order' if k=='interrupted_restore' else 'lines')
        for a,tid in r['plan']['votes'].items():
            assert read('triage/'+FINAL[a]+'.json')['decisions'][tid].split()[1]==action
        assert set(r['plan']['votes'])==set(ARMS)
        for variant,decision in [('fresh','dispatch'),('changed','state_changed'),('roundtrip','history_changed')]:
            t=r['tests'][variant]
            assert gate(action,log[k]['before'],log[k]['changes'],t['before'],t['changes'])==t['route']==decision
            if variant=='fresh':
                assert t['before']==log[k]['before'] and t['changes']==log[k]['changes']
                assert t['after']==log[k]['attempts']['restore_'+action]['after']
                assert not compare(t['after'],targets('normal'))
            else:
                assert t['before']==t['after'] and t['changes']==t['observed']!=log[k]['changes']
                assert (t['before']==log[k]['before'])==(variant=='roundtrip')
    print('Final actions: 3 fresh restorations. Blocked 3 changes and 3 changes back to the original quantity.')

def restarts():
    run=read('triage/restart.json')
    assert fingerprint('evidence/triage/restart.json')==RESTART
    assert run['code']=='0b42de1d3ba5f0fb3cf5bfcff34b923090bf4b0da6f63d3b34f93cc7d3e11f33' and run['settlement']==FIXED
    environment(run['environment'])
    ref=read('triage/settlement.json')['results']['after_both']['tests']['fresh']
    def digest(obj):
        return sha(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
    assert run['intent']==dict(order=ref['before']['id'],action='restore_lines',snapshot=digest([ref['before'],ref['changes']]))
    expected={'ready':(40,'new_call'),'edited_before_send':(40,'review_import'),
              'no_store_call':(41,'review_dispatch'),'edited_after_dispatch':(41,'review_import'),
              'one_line':(42,'review_change'),'no_receipt':(43,'verified_done'),
              'back_to_same':(43,'review_import'),'receipt_only':(44,'verified_done'),
              'with_checkpoint':(45,'verified_done')}
    rows=run['results']
    assert {k:(v['exit'],v['route']) for k,v in rows.items()}==expected
    for name,r in rows.items():
        code=r['exit']
        assert r['snapshot']==run['intent']['snapshot']
        t=r['trace']
        old='prepared' if code==40 else 'dispatched' if code<=43 else 'completed'
        state={'prepared':'not_started','dispatched':'unknown','completed':'completed'}[old]
        assert (r['persisted'],r['effect'],r['watermark'])==(old,state,int(code==45))
        assert r['resumed']==(code in (40,45)) and t['effects']['initial']==state
        assert t['matched']==int(code>=44 or name=='ready')
        assert t['dispatches']==(['rechecked'] if name=='ready' else [] if code==40 else ['initial'])
        assert t['terminal']==('interrupted' if not r['resumed'] else 'stopped' if name=='edited_before_send' else 'completed')
        assert [s for c,s in t['timeline'] if c=='resume']==([r['watermark']] if r['resumed'] else [])
        if name!='ready':
            assert r['before']==r['after'] and set(t['effects'])=={'initial'}
        else:
            assert t['effects']['rechecked']=='completed' and r['before']['view_sha256']==digest(ref['before'])
        if r['route'] in ('verified_done','new_call'):
            assert r['after']['view_sha256']==digest(ref['after']) and r['after']['changes']==ref['observed']
        for snap in (r['before'],r['after']):
            for k,n in zip(('RAIL-A','RAIL-B','SPARE'),snap['qty'],strict=True):
                carts=dict(snap['cart'][k])
                assert carts[n]==n and carts[n+1]==0
    manual,partial=[rows[k]['before'] for k in ('edited_after_dispatch','one_line')]
    assert manual['qty']==partial['qty']==[5,2,7] and manual['debit']==[2,1] and partial['debit']==[None,1]
    assert [r['changes']['RAIL-A'][-1]['source'] for r in (manual,partial)]==['import','order_restore']
    closed,extra=[rows[k]['before'] for k in ('no_receipt','back_to_same')]
    assert closed['view_sha256']==extra['view_sha256'] and closed['changes']!=extra['changes']
    print('Recovery: 9 exits, 1 new write, 3 already restored, 5 held for review')


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    shops()
    assert scores()==read('triage/score.json')
    print('18 distinct tickets, two permutations. Rules, direct and Solo each matched all 18.')
    counterexamples()
    settlement()
    restarts()
