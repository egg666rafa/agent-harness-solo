"""Controlled interruptions and manual refunds, using stock WooCommerce in disposable stores."""
import argparse
import json
from pathlib import Path

from retail import CONTRACT, OUT, PLAN, assets
from store import ROOT, VERSIONS, docker, sha, shop

P = CONTRACT['shop']
SKUS=list(P['seed'])
NAMES=list(P['scenarios'])
DRIVER=ROOT/'after_sales.php'
CASES=OUT/'after_sales.json'
FAULTS={'before_line':['woocommerce_product_set_stock',1],
        'after_first':['woocommerce_reduce_order_item_stock',1],
        'after_both':['woocommerce_reduce_order_item_stock',2]}
REFUNDS={'partial_good':(1,12,True),'partial_bad':(1,12,False),'full_save':(2,24,True),
         'delete_after_refund':(2,24,False),'money_only':(0,3,True)}
SEED='Type,SKU,Name,Published,Stock,In stock?,Regular price\n'+''.join(
    f'simple,{k},{k},1,{qty},1,{price}\n' for k,(qty,price) in P['seed'].items())

def targets(name):
    return dict(zip(SKUS,P['scenarios'][name][1]+[P['seed'][SKUS[2]][0]],strict=True))

def quantities(state):
    return [state['products'][k]['qty'] for k in SKUS]

def check_static(start, state):
    assert (state['storage'],state['wc'],state['id'])==(start['storage'],start['wc'],start['id'])
    assert set(state['products'])==set(SKUS)
    for k,(q,price) in P['seed'].items():
        item=state['products'][k]
        assert item['id']==start['products'][k]['id'] and item['price']==str(price)
        assert item['manage'] and item['status']=='instock'
        if k==SKUS[2]:assert item['qty']==q
        if 'cart' in item:
            for c in item['cart']:
                ok=c['request']<=item['qty']
                assert c['added']==(c['request'] if ok else 0)
                assert c['sku']==(k if ok else None) and c['unit']==(str(price) if ok else None)

def compare(state,goal):
    wrong=[]
    for k,limit in goal.items():
        item=state['products'][k]
        tests={c['request']:c['added'] for c in item['cart']}
        if (item['qty']!=limit or item['held'] or tests[limit]!=limit or tests[limit+1]!=0):
            wrong.append(k)
    return wrong

class Session:
    def __init__(self,w,mode):
        self.w,self.mode,self.order=w,mode,0
        docker('cp',DRIVER,w.wp+':/tmp/after.php')
        self.invoke('configure')
        receipt=w.load(SEED,False)
        assert receipt['counts']['imported']==3 and receipt['counts']['failed']==0
        self.order=self.invoke('pending',lines=P['order'])['order']
        s=self.get()
        assert s['status']=='pending' and not s['flag'] and s['storage']==mode
        assert s['wc']==w.version and list(s['lines'])==SKUS[:2]
        assert quantities(s)==[5,3,7] and [p['held'] for p in s['products'].values()]==[2,1,0],s
        self.seed=s
        w.snapshot('pending')

    def invoke(self,op,**args):
        req=json.dumps(dict(op=op,storage=self.mode,order=self.order,**args)).encode()
        out=self.w.cmd('wp','--user=1','eval-file','/tmp/after.php',data=req)
        if out.count(b'AFTER_SALES:')!=1:raise RuntimeError(out[-300:])
        reply=json.loads(out.split(b'AFTER_SALES:')[1].splitlines()[0])
        if op not in ('configure','observe','pending'):
            stop=args.get('stop') or (['woocommerce_restore_order_item_stock',1] if args.get('interrupt') else None)
            expected={'stopped':stop[0],'occurrence':stop[1]} if stop else {'finished':op}
            assert reply==expected,(reply,expected)
        return reply

    def get(self,test=None):
        return self.invoke('observe',skus=SKUS,test=test)

    def one(self,name):
        self.w.restore('pending')
        assert self.get()==self.seed
        goal=targets(name)
        steps=[]
        def step(op,last=False,**kwargs):
            receipt=self.invoke(op,**kwargs)
            view=self.get(goal if last else None)
            check_static(self.seed,view)
            steps.append(dict(op=op,params=kwargs,receipt=receipt,view=view))
        if name!='never_debited':
            step('process',stop=FAULTS.get(name))
            assert steps[-1]['view']['status']=='processing'
        if name in REFUNDS:
            qty,amount,ret=REFUNDS[name]
            step('refund',name not in ('full_save','delete_after_refund'),units=qty,amount=amount,restock=ret)
            if name=='full_save':step('save',True)
            if name=='delete_after_refund':
                step('hold')
                step('delete',True)
        else:
            step('cancel',True,interrupt=name=='interrupted_restore')
        final=steps[-1]['view']
        wrong=compare(final,goal)
        print(self.w.version,self.mode,name,quantities(final),wrong,flush=True)
        return dict(steps=steps,goal=goal,mismatch=wrong)

def run(version,mode,subset=NAMES):
    assets(prefix='wc')
    VERSIONS['11.1.0']=('wc1110','wc-1110-checksums')
    with shop(version) as w:
        s=Session(w,mode)
        rows={name:s.one(name) for name in subset}
    return dict(environment=w.receipt,initial=s.seed,rows=rows)

def bundle():
    return dict(contract=sha(PLAN.read_bytes()),code={f:sha((ROOT/f).read_bytes()) for f in
               ('after_sales.py','after_sales.php','store.py','store.php')},
               shops={version+'-'+mode:run(version,mode) for version,mode in P['stores']})

def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['sample','save','recheck'])
    args=p.parse_args()
    if args.mode=='sample':
        sample=run(*P['stores'][0],['normal','before_line','after_first','interrupted_restore','delete_after_refund','full_save'])
        (ROOT/'.local/tmp/sample.json').write_text(json.dumps(sample,indent=2),encoding='utf8')
        return
    fresh=bundle()
    if args.mode=='save':
        with CASES.open('x',encoding='utf8',newline='\n') as f:
            json.dump(fresh,f,indent=2,ensure_ascii=False)
            f.write('\n')
    else:
        archived=json.loads(CASES.read_bytes())
        for g in (archived,fresh):
            for row in g['shops'].values():
                assert row['environment']['cleanup']
                del row['environment']['network']
        assert archived==fresh,'Business, environment or driver changed'
        print('All shop states agree')

if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    main()
