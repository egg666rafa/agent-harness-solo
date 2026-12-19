"""Order counts and amount checks in Olist. No order identifiers leave memory."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from datetime import datetime
from decimal import Decimal
from io import BytesIO, TextIOWrapper
import json
import sqlite3
from urllib.request import Request, urlopen
from zipfile import ZipFile

from store import CACHE, ROOT, sha

ZIP = CACHE / 'olist-v2.zip'
OUTPUT = ROOT / 'evidence/fulfillment.json'
SOURCE = dict(
    author='Olist', title='Brazilian E-Commerce Public Dataset by Olist',
    page='https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce',
    metadata='https://www.kaggle.com/api/v1/datasets/view/olistbr/brazilian-ecommerce',
    version=2, updated='2021-10-01T19:08:27.97Z',
    download='https://www.kaggle.com/api/v1/datasets/download/olistbr/brazilian-ecommerce?datasetVersionNumber=2',
    license='CC BY-NC-SA 4.0', terms='https://creativecommons.org/licenses/by-nc-sa/4.0/',
    changes='Filtered, joined and aggregated for noncommercial study. The Olist-derived summaries and examples use the same license.',
    sha256='967e41e04fc306fe604e2a693f488995a8b41e5047418f8a5c8e4abd6deca784',
    members={
        'orders':'8df58ef3d2d7e9944010f7beecd9b75367f5588ec6e3c91cec19ae3345ef9ecf',
        'order_items':'0bc4d068c4fe38cbb01bd90e8746e3c613fe7b4baef75fab7b0e329701c3e279',
        'order_payments':'4f713964f2815dbbaa40b9488268c55aac3627bfce5aa96cf58d1f3616de3cc0'})


def archive(fetch=False):
    if fetch and not ZIP.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        request = Request(SOURCE['download'], headers={'User-Agent':'CommerceAgentLab/2.0'})
        with urlopen(request, timeout=150) as response:
            data = response.read(52_000_001)
        if sha(data) != SOURCE['sha256']:
            raise ValueError('Olist download changed. Verify the version and the archive.')
        with ZIP.open('xb') as out:
            out.write(data)
    data = ZIP.read_bytes()
    if sha(data) != SOURCE['sha256']:
        raise ValueError('Unexpected Olist ZIP')
    return BytesIO(data)


def records(files, name):
    data = files.read('olist_'+name+'_dataset.csv')
    if sha(data) != SOURCE['members'][name]:
        raise ValueError('Unexpected CSV in Olist archive: '+name)
    with TextIOWrapper(BytesIO(data), encoding='utf8', newline='') as raw:
        yield from enumerate(csv.DictReader(raw), 2)


def cents(value):
    amount = Decimal(value)*100
    if not amount.is_finite() or amount != int(amount):
        raise ValueError('Invalid money field')
    return int(amount)


def load(files, db):
    db.executescript("""
        PRAGMA temp_store=MEMORY;
        CREATE TABLE canceled (id TEXT PRIMARY KEY, n INTEGER UNIQUE);
        CREATE TABLE item (id TEXT, seq INTEGER, amount INTEGER, PRIMARY KEY(id,seq));
        CREATE TABLE payment (id TEXT, seq INTEGER, amount INTEGER, PRIMARY KEY(id,seq));
    """)
    seen, canceled, statuses = set(), {}, Counter()
    for n, r in records(files, 'orders'):
        k = r['order_id']
        assert k and k not in seen
        seen.add(k)
        statuses[r['order_status']] += 1
        if r['order_status'] != 'canceled':
            continue
        carrier = r['order_delivered_carrier_date']
        customer = r['order_delivered_customer_date']
        stamps = [datetime.fromisoformat(s) for s in
                  (r['order_purchase_timestamp'],r['order_approved_at'],carrier,customer) if s]
        assert r['order_purchase_timestamp'] and sorted(stamps) == stamps
        assert not customer or carrier
        event = 'both' if customer else 'carrier' if carrier else 'neither'
        canceled[k] = (n, stamps[0].year, event)
        db.execute('INSERT INTO canceled VALUES(?,?)', (k,n))
    items, payments = defaultdict(list), defaultdict(list)
    rows = {'orders':len(seen)}
    for table, target, column in [('item', items, 'order_item_id'), ('payment', payments, 'payment_sequential')]:
        source = 'order_'+table+'s'
        rows[source] = 0
        for n, r in records(files, source):
            rows[source] += 1
            k = r['order_id']
            assert k in seen
            if k not in canceled:
                continue
            value = (cents(r['price']) + cents(r['freight_value']) if table == 'item'
                     else cents(r['payment_value']))
            target[k].append((n,value))
            db.execute(f'INSERT INTO {table} VALUES(?,?,?)', (k,int(r[column]),value))
    return statuses, rows, canceled, items, payments


def analyze():
    with ZipFile(archive()) as files, closing(sqlite3.connect(':memory:')) as db:
        statuses, rows, canceled, items, payments = load(files, db)
        # Direct joins repeat the opposite side's amount. Preserve absent details as NULL.
        direct = {k:(count,i,p,di,dp) for k,count,i,p,di,dp in db.execute("""
            SELECT c.id, count(*), SUM(i.amount), SUM(p.amount),
                   SUM(DISTINCT i.amount), SUM(DISTINCT p.amount) FROM canceled c
            LEFT JOIN item i USING(id) LEFT JOIN payment p USING(id) GROUP BY c.id
        """)}
        inner = db.execute("""
            SELECT count(*), count(DISTINCT c.id) FROM canceled c
            JOIN item i USING(id) JOIN payment p USING(id)
        """).fetchone()
        grouped = {k:(i,p) for k,i,p in db.execute("""
            WITH a AS (SELECT id, SUM(amount) AS goods FROM item GROUP BY id),
                 b AS (SELECT id, SUM(amount) AS paid FROM payment GROUP BY id)
            SELECT c.id, a.goods, b.paid FROM canceled c LEFT JOIN a USING(id) LEFT JOIN b USING(id)
        """)}
    assert direct.keys() == grouped.keys() == canceled.keys() == payments.keys()
    buckets, cases = Counter(), {}
    for k, (n,year,event) in canceled.items():
        a,b = items[k],payments[k]
        i = sum(v for _,v in a) if a else None
        p = sum(v for _,v in b)
        assert grouped[k] == (i,p)
        # Independent arithmetic for every row of the direct join, including missing items.
        assert direct[k][:3] == (max(len(a),1)*len(b), i*len(b) if a else None, p*max(1,len(a)))
        _,gi,gp,di,dp = direct[k]
        assert di == (sum({v for _,v in a}) if a else None) and dp == sum({v for _,v in b})
        collapse = 'goods' if di != i else 'payment' if dp != p else 'none'
        if a:
            assert not (di != i and dp != p)
        result = ('absent' if not a else 'different' if i != p else
                  'repeated_goods' if gi != gp and len(b)>1 else 'repeated_payment' if gi != gp else 'equal')
        buckets[(year,event,len(a),len(b),result,gi!=gp if a else None,
                 di!=dp if a else None,collapse if a else 'unmatched')] += 1
        if n in (399,1060,1813,2923,8793,25653,27291,35601,45969):
            cases[str(n)] = dict(event=event,item_rows=[r for r,_ in a],payment_rows=[r for r,_ in b],
                                 direct_cents=[gi,gp],distinct_cents=[di,dp],grouped_cents=[i,p],result=result)
    groups = [dict(year=y,event=s,items=i,payments=p,result=r,direct_diff=d,distinct_diff=u,collapse=t,orders=num)
              for (y,s,i,p,r,d,u,t),num in sorted(buckets.items())]
    summary = summarize(groups)
    assert list(inner) == [summary['inner_rows'],summary['comparable']]
    assert sum(v[0] for v in direct.values()) == summary['left_rows']
    assert statuses['canceled'] == summary['canceled']
    return dict(source=SOURCE,rows=rows,statuses=dict(sorted(statuses.items())),
                unit='One order, purchase year. carrier = carrier date only. both = both dates. neither = no dates.',
                money='Integer cents, [sum(price + freight_value), sum(payment_value)]. Missing items have no comparable amount.',
                scope='No cancellation timestamp, confirmed returns, refunds or restock outcomes. Separate from WooCommerce and UCI.',
                groups=groups,summary=summary,examples=cases)


def summarize(groups):
    def count(**match):
        return sum(g['orders'] for g in groups if all(g[k]==v for k,v in match.items()))
    events = {key:count(event=key) for key in ('neither','carrier','both')}
    return dict(canceled=count(),events=events,carrier_present=events['carrier']+events['both'],
                missing_items=count(items=0),comparable=count()-count(items=0),
                item_rows=sum(g['orders']*g['items'] for g in groups),
                payment_rows=sum(g['orders']*g['payments'] for g in groups),
                inner_rows=sum(g['orders']*g['items']*g['payments'] for g in groups),
                left_rows=sum(g['orders']*max(1,g['items'])*g['payments'] for g in groups),
                direct_diff=count(direct_diff=True),distinct_diff=count(distinct_diff=True),
                grouped_diff=count(result='different'),
                collapsed_goods=count(collapse='goods'),collapsed_payment=count(collapse='payment'),
                repeated_goods=count(result='repeated_goods'),repeated_payment=count(result='repeated_payment'))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    parser=argparse.ArgumentParser()
    parser.add_argument('mode', choices=['fetch','save','recheck'])
    mode=parser.parse_args().mode
    if mode == 'fetch':
        archive(True)
        print('Olist source verified:',ZIP)
    else:
        result=analyze()
        if mode == 'save':
            with OUTPUT.open('x', encoding='utf8', newline='\n') as out:
                json.dump(result,out,indent=2,ensure_ascii=False)
                out.write('\n')
        else:
            assert result==json.loads(OUTPUT.read_bytes())
        print('Olist',result['rows'],result['summary'])
