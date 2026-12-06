from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from .ledger import dumps


TURN_ID = re.compile(r'[a-f0-9]{32}')
TRACE_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,95}')
# Local categories are richer than the frozen EvalHarness terminal vocabulary.
FAILURES = {
    'invalid_output_format': ('agent_contract', 'AGENT_FAIL'),
    'duplicate_tool_call_id': ('agent_contract', 'AGENT_FAIL'),
    'missing_artifact': ('delivery', 'AGENT_FAIL'),
    'delivery_content_mismatch': ('delivery', 'AGENT_FAIL'),
    'behavior_verification_failed': ('delivery', 'AGENT_FAIL'),
    # A runtime control/stop is not independent proof of a capability failure.
    'delivery_scope_blocked': ('policy', None),
    'repeated_tool_errors': ('repair_stop', None),
    'repair_attempt_budget': ('repair_stop', None),
    'tool_policy_blocked': ('policy', None),
    'tool_not_approved': ('policy', None),
    'git_unavailable': ('environment', 'ENV_OR_GRADER_ERROR'),
    'network_timeout': ('transport', 'NETWORK_TIMEOUT'),
    'network_unavailable': ('transport', 'NETWORK_TIMEOUT'),
    'provider_transient': ('provider', 'PROVIDER_ERROR'),
    'provider_error': ('provider', 'PROVIDER_ERROR'),
    'provider_access_denied': ('provider', 'PROVIDER_ERROR'),
    'provider_protocol_error': ('provider', 'PROVIDER_ERROR'),
    'provider_usage_unknown': ('provider', 'PROVIDER_ERROR'),
    'environment_error': ('environment', 'ENV_OR_GRADER_ERROR'),
    'sandbox_unavailable': ('environment', 'ENV_OR_GRADER_ERROR'),
    'sandbox_cleanup_unconfirmed': ('environment', 'ENV_OR_GRADER_ERROR'),
    'budget_stopped': ('limits', 'BUDGET_STOPPED'),
    'run_limit': ('limits', 'BUDGET_STOPPED'),
}
TOOL_CODES = frozenset({'bad_tool_arguments','unknown_tool_name','tool_policy_blocked','tool_not_approved',
                        'tool_plan_superseded','delivery_scope_blocked','sandbox_unavailable','sandbox_cleanup_unconfirmed'})
NON_INCIDENTS = frozenset({'tool_policy_blocked','tool_not_approved','tool_plan_superseded','delivery_scope_blocked'})


def trace_links(events, usage, effects):
    """Report observable associations, not a claim that all execution was captured."""
    starts={'model':Counter(),'tool':Counter()};ends={'model':Counter(),'tool':Counter()}
    model_ids=set();usage_ids={row['id'] for row in usage}
    tool_receipts={};effect_events={}
    for event in events:
        kind,data=event['kind'],event['payload']
        if kind in ('trace.model_start','trace.model_result'):
            key=data.get('call')
            (starts if kind.endswith('start') else ends)['model'][key]+=1
            if kind.endswith('start'):model_ids.add(key)
        elif kind in ('trace.tool_start','trace.tool_result'):
            key=(data.get('model_call'),data.get('call'))
            (starts if kind.endswith('start') else ends)['tool'][key]+=1
            if kind.endswith('result'):tool_receipts[data.get('call')]=data.get('receipt_output_sha256')
        elif kind in ('trace.effect','trace.effect_reconciled'):
            effect_events[data.get('call')]=data.get('state')
    summary={name:dict(starts=sum(starts[name].values()),results=sum(ends[name].values()),
                       missing_result=sum((starts[name]-ends[name]).values()),
                       result_without_start=sum((ends[name]-starts[name]).values())) for name in starts}
    summary['usage']=dict(model_starts_without_usage=len(model_ids-usage_ids),usage_without_model_start=len(usage_ids-model_ids))
    if effects is None:
        summary['effects']=None
    else:
        matched=0;unverified=0;mismatch=0
        for row in effects:
            receipt=(row['detail'] or {}).get('output_sha256')
            observed=tool_receipts.get(row['call'])
            if receipt is None or observed is None:unverified+=1
            elif receipt==observed:matched+=1
            else:mismatch+=1
        summary['effects']=dict(states=dict(Counter(row['state'] for row in effects)),
                                state_event_mismatch=sum(effect_events.get(row['call'])!=row['state'] for row in effects),
                                receipt_matched=matched,receipt_unverified=unverified,receipt_mismatch=mismatch)
    return summary


def read_turn(db_path, turn):
    """Read finalized evidence in one SQLite snapshot without starting the runtime."""
    if not isinstance(turn, str) or not TURN_ID.fullmatch(turn):
        raise ValueError('需要一个有效的 Solo 轮次 ID')
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute('BEGIN')
        row = c.execute('''SELECT id,created,user,attachments,settings,state,reply,conversation,summary,
                           artifact IS NOT NULL AS has_artifact, snapshot IS NOT NULL AS has_snapshot
                           FROM turns WHERE id=?''', (turn,)).fetchone()
        if row is None or row['state'] not in ('completed','failed','stopped','interrupted'):
            raise ValueError('轮次不存在或尚未终止')
        turn_record = dict(row)
        for field in ('attachments','settings'):
            turn_record[field] = json.loads(turn_record[field])
        events = [dict(seq=r['seq'],kind=r['kind'],payload=json.loads(r['payload'])) for r in
                  c.execute('SELECT seq,kind,payload FROM events WHERE turn=? ORDER BY seq',(turn,))]
        refs = [dict(r) for r in c.execute('SELECT id,body FROM refs WHERE turn=? ORDER BY id',(turn,))]
        usage = [dict(r) for r in c.execute('''SELECT id,day,kind,reserved,input,output,state
                                               FROM usage WHERE turn=? ORDER BY rowid''',(turn,))]
        tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        effects=None
        if 'effects' in tables:
            effects=[{**dict(r),'volatile':bool(r['volatile']),'detail':json.loads(r['detail'])} for r in
                     c.execute('SELECT seq,call,tool,state,volatile,detail FROM effects WHERE turn=? ORDER BY seq',(turn,))]
        checkpoint=None
        if 'recoveries' in tables:
            row=c.execute('SELECT watermark,event_seq FROM recoveries WHERE turn=?',(turn,)).fetchone()
            checkpoint=dict(row) if row else None
    full = any(e['kind']=='trace.run_start' and e['payload'].get('schema')=='solo-trace-v1' for e in events)
    return dict(schema='solo-private-trace-v1',private=True,coverage='recorded' if full else 'legacy_partial',
                turn=turn_record,events=events,refs=refs,usage=usage,effects=effects,
                recovery_checkpoint=checkpoint,links=trace_links(events,usage,effects))


def classify_turn(record):
    """Safe local triage view: only typed system fields, never raw event payload text."""
    counts = Counter()
    dispatches = set()
    pending_requests = set()
    requests = Counter()
    failure = None;delivery = None
    for event in record['events']:
        kind,data = event['kind'],event['payload']
        if kind=='trace.run_result':
            failure=data.get('failure_code');delivery=data.get('delivery')
        elif kind=='trace.model_start':
            pending_requests.add(data.get('call'))
            requests['attempts_started']+=1
            if data.get('retry_of'):requests['retries_started']+=1
        elif kind=='trace.model_result':
            pending_requests.discard(data.get('call'))
            if data.get('code') in FAILURES:counts[data['code']]+=1
        elif kind=='trace.model_retry':requests['retries_scheduled']+=1
        elif kind=='trace.model_retry_blocked':requests['retries_blocked']+=1
        elif kind in ('trace.tool_dispatch','trace.tool_result'):
            key=(data.get('model_call'),data.get('call'))
            if kind=='trace.tool_dispatch':dispatches.add(key)
            else:
                state,code=data.get('state'),data.get('failure_code')
                was_dispatched=key in dispatches
                dispatches.discard(key)
                if code in TOOL_CODES and (code!='bad_tool_arguments' or (state=='not_dispatched' and not was_dispatched)):
                    counts[code]+=1
                if state in ('nonzero_exit','unconfirmed'):counts['tool_'+state]+=1
                elif state=='not_dispatched' and code not in TOOL_CODES:counts['tool_not_dispatched_unclassified']+=1
    if dispatches:counts['tool_dispatch_without_receipt']+=len(dispatches)
    if pending_requests:counts['model_request_without_receipt']+=len(pending_requests)

    coverage,state=record['coverage'],record['turn']['state']
    eval_status=None
    if state=='failed' and coverage=='recorded' and failure in FAILURES:
        code=failure
        domain,eval_status=FAILURES[code]
        route=('dev_candidate' if eval_status=='AGENT_FAIL' else
               'operations_only' if eval_status is not None else 'local_review')
    elif state=='stopped':
        domain,code,route='control','user_stopped','local_only'
    elif state=='interrupted':
        domain,code,route='control','service_interrupted','local_review'
    elif state=='completed':
        domain,code='completion','completed_ungraded'
        route='local_review' if (requests['retries_started'] or counts.keys()-NON_INCIDENTS or
                (delivery and delivery.get('status')=='unverified')) else 'local_only'
    else:
        domain,code,route='unknown','unclassified_failure','local_review'
    return dict(schema='solo-triage-v1',run_id=record['turn']['id'],coverage=coverage,state=state,
                terminal=dict(domain=domain,code=code,eval_status=eval_status),route=route,
                root_cause='unknown',
                delivery=({'status':delivery['status'],'version':delivery['version'],
                           'verification_scope':delivery.get('verification_scope'),
                           'behavior_status':(delivery.get('behavior') or {}).get('status')} if delivery else None),
                signals=[dict(code=k,count=v) for k,v in sorted(counts.items())],
                requests={**{k:requests[k] for k in ('attempts_started','retries_scheduled','retries_started','retries_blocked')},
                          'unknown_usage':sum(row['state']=='unknown' for row in record['usage'])})


def eval_trace(record, case_id, source_family):
    """Project only machine-observed signals; never copy user or provider text."""
    if not all(isinstance(n,str) and TRACE_ID.fullmatch(n) for n in (case_id,source_family)):
        raise ValueError('case-id / source-family 必须为小写、非私密标签（最多 96 个字符）')
    if record['coverage']!='recorded' or record['turn']['state']!='failed':
        raise ValueError('只将带运行轨迹的失败轮投影为 Dev 样本；完成不等于 PASS，手动停止不算失败')
    classification=classify_turn(record)
    code=classification['terminal']['code']
    eval_status=classification['terminal']['eval_status']
    if eval_status is None:
        raise ValueError('没有结构化失败分类，不能自动推断评测终态')
    rows = [dict(schema='evalharness-trace-v1',split='dev_expansion',sanitized=True,
                 run_id=record['turn']['id'],harness_id='agentharness-solo',case_id=case_id,source_family=source_family)]

    def add(kind, evidence, detail):
        rows.append(dict(seq=len(rows),kind=kind,code=evidence,detail=detail))

    scheduled = {e['payload'].get('retry_of'):e['payload'].get('code') for e in record['events']
                 if e['kind']=='trace.model_retry'}
    if classification['terminal']['domain']=='agent_contract' and any(row['code']=='bad_tool_arguments' for row in classification['signals']):
        add('evidence','bad_tool_arguments','The runtime rejected a registered tool call at schema validation without dispatching it.')
    for event in record['events']:
        data=event['payload']
        if event['kind']=='trace.model_result' and data.get('code') in ('network_timeout','network_unavailable'):
            add('evidence','network_timeout','A model transport attempt did not complete.')
        if event['kind']=='trace.model_start' and data.get('retry_of'):
            if scheduled.get(data['retry_of']) in ('network_timeout','network_unavailable','provider_transient'):
                add('evidence','network_retry','A model request retried after a transient transport or gateway failure.')
            else:
                add('evidence','observed_context','A model request retried with a response-format correction.')
    if code=='invalid_output_format':
        add('evidence','invalid_output_format','The final model attempt violated the required response format; no tools from that attempt were dispatched.')
    if code=='duplicate_tool_call_id':
        add('evidence','invalid_output_format','The model reused a tool-call identifier; the duplicated call was not dispatched.')
    if code=='missing_artifact':
        add('evidence','missing_artifact','A predeclared required file was absent from the candidate delivery.')
    if code=='behavior_verification_failed':
        add('evidence','observed_context','The separately executed declared behavior check did not pass; causal attribution is not established.')
    add('terminal',eval_status,'')
    body=('\n'.join(map(dumps,rows))+'\n').encode()
    if len(rows)>65 or len(body)>64*1024:
        raise ValueError('评测轨迹超过 V2 契约上限')
    return body


def main():
    parser=argparse.ArgumentParser(description='Export a terminal Solo turn without invoking any model.')
    parser.add_argument('--db',type=Path,default=Path(__file__).resolve().parents[1]/'.state'/'solo.sqlite3')
    parser.add_argument('--turn',required=True)
    parser.add_argument('--format',choices=('private','triage','eval'),required=True)
    parser.add_argument('--case-id')
    parser.add_argument('--source-family')
    parser.add_argument('--out',type=Path,required=True,help='New local output file; never overwrites an existing file.')
    args=parser.parse_args()
    try:
        record=read_turn(args.db,args.turn)
        if args.format=='eval':
            body=eval_trace(record,args.case_id,args.source_family)
        else:
            if args.case_id or args.source_family:raise ValueError('case-id / source-family 只用于 eval 导出')
            body=(dumps(classify_turn(record) if args.format=='triage' else record)+'\n').encode()
        with args.out.open('xb') as stream:stream.write(body)
    except (ValueError,OSError,sqlite3.Error) as exc:
        parser.exit(2,f'{exc}\n')


if __name__=='__main__':main()
