"""Local invoice lookups only. No customer identifiers leave the private SQLite database."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from datetime import datetime,timedelta
from io import BytesIO, StringIO
import csv
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

from store import ROOT, CACHE, sha

PLAN = ROOT/'data/after_sales.json'
CONTRACT = json.loads(PLAN.read_bytes())
OUT = ROOT/'evidence'
SQL = ROOT/'.local/tmp/invoices.sqlite3'
CUTOFF = '2010-12-01'
SHEETS = [
    ('main', 'uci-retail.zip', 'Online Retail.xlsx',
     ['InvoiceNo','StockCode','Description','Quantity','InvoiceDate','UnitPrice','CustomerID','Country']),
    ('prior', 'uci-retail-ii.zip', 'online_retail_II.xlsx',
     ['Invoice','StockCode','Description','Quantity','InvoiceDate','Price','Customer ID','Country'])
]
WINDOWS = ('d30','d90','main','extended')
COLUMNS = ('sheet_row','group','units',*WINDOWS,'unique_source','unique_row','capacity','overbooked',
           'distinct_hit','distinct_source','distinct_row','distinct_capacity','distinct_conflict')
PRODUCT = re.compile(r'[0-9]{5}[a-zA-Z]*')
INVOICE = re.compile(r'[0-9]+')

def assets(fetch=False, prefix=''):
    CACHE.mkdir(parents=True, exist_ok=True)
    for name,(url,expected) in CONTRACT['assets'].items():
        if not name.startswith(prefix):
            continue
        path=CACHE/name
        if fetch and not path.exists():
            with urlopen(Request(url,headers={'User-Agent':'CommerceAgentLab/2.0'}),timeout=150) as res:
                data=res.read(65_000_001)
            if sha(data)!=expected:
                raise ValueError('Download changed: '+name)
            with path.open('xb') as stream:
                stream.write(data)
        if not path.is_file() or sha(path.read_bytes())!=expected:
            raise ValueError('Missing/changed '+name+' (retail.py fetch for missing files)')

def records(sheet):
    values=sheet.values
    next(values)
    for i,(invoice,sku,_,units,stamp,price,customer,_) in enumerate(values,2):
        assert int(units)==units and stamp.microsecond==0
        assert invoice is not None and sku is not None and price is not None
        # Keep the exact decimal as parsed; never compare a rounded pound value.
        price=Decimal(str(price))
        assert price.is_finite()
        inv,sku=str(invoice),str(sku)
        kind='C' if inv.upper().startswith('C') else 'sale' if INVOICE.fullmatch(inv) else 'other'
        reason=('missing_id' if customer is None else 'code' if not PRODUCT.fullmatch(sku)
                else 'price' if price<=0 else 'sign' if units>=0 else 'eligible')
        yield (i,inv,sku,int(units),stamp.isoformat(' '),str(price.normalize()),customer,kind,reason)

def ingest():
    from openpyxl import load_workbook
    assets(prefix='uci')
    SQL.parent.mkdir(parents=True,exist_ok=True)
    # Only replace our own derived local cache after both inputs have been validated.
    with tempfile.TemporaryDirectory(dir=SQL.parent) as scratch:
        temp=Path(scratch)/SQL.name
        db=sqlite3.connect(temp)
        try:
            db.execute('PRAGMA temp_store=MEMORY')
            db.execute('CREATE TABLE sources(name PRIMARY KEY, hash, rows, sheet)')
            for name,file,book,columns in SHEETS:
                with ZipFile(CACHE/file) as z:
                    assert z.namelist()==[book]
                    workbook=load_workbook(BytesIO(z.read(book)),read_only=True,data_only=True)
                sheet=workbook.worksheets[0]
                assert list(next(sheet.values))==columns
                db.execute(f'CREATE TABLE {name}(id INTEGER PRIMARY KEY, invoice, sku, units INTEGER, stamp, price, buyer, kind, reason)')
                db.executemany(f'INSERT INTO {name} VALUES(?,?,?,?,?,?,?,?,?)',records(sheet))
                size=db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                db.execute('INSERT INTO sources VALUES(?,?,?,?)',(name,sha((CACHE/file).read_bytes()),size,sheet.title))
                print(name,sheet.title,size,flush=True)
                workbook.close()
            db.commit()
        finally:
            db.close()
        temp.replace(SQL)

def distribution(rows,key):
    counts=Counter('none' if row[key]==0 else 'one' if row[key]==1 else 'many' for row in rows)
    return {k:counts[k] for k in ['none','one','many']}

def summarize(rows):
    use=[r for r in rows if r['group']=='eligible']
    assert use and len({r['sheet_row'] for r in rows})==len(rows)
    group=defaultdict(list)
    distinct=defaultdict(list)
    for r in rows:
        if r['group']!='eligible':
            assert all(r[k]=='' for k in COLUMNS[3:])
            continue
        values=[r[k] for k in WINDOWS]
        assert min(values)>=0 and r['d30']<=r['d90']<=r['extended'] and r['main']<=r['extended'] and r['units']>0
        if r['extended']==1:
            assert r['unique_source'] in ('main','prior') and r['unique_row']>1 and r['capacity']>=r['units']
            group[r['unique_source'],r['unique_row']].append(r)
        else:
            assert all(r[k]=='' for k in COLUMNS[7:10]) and not r['overbooked']
        if r['distinct_hit']!='':
            assert 0<=r['distinct_hit']<=r['extended']
            if r['distinct_hit']==1:
                assert r['distinct_capacity']>=r['units'] and r['distinct_row']>1 and r['distinct_source'] in ('main','prior')
                distinct[r['distinct_source'],r['distinct_row']].append(r)
            else:assert all(r[k]=='' for k in COLUMNS[-4:-1]) and not r['distinct_conflict']
        else:assert all(r[k]=='' for k in COLUMNS[-5:])
    conflicts=[]
    for subset in group.values():
        assert len({r['capacity'] for r in subset})==1
        conflict=int(sum(r['units'] for r in subset)>subset[0]['capacity'])
        assert all(r['overbooked']==conflict for r in subset)
        if conflict:
            conflicts.append([r['sheet_row'] for r in subset])
    transitions={}
    for left,right in [('d30','extended'),('main','extended')]:
        transitions[left+'_to_'+right]=dict(Counter(str(min(2,r[left]))+'->'+str(min(2,r[right])) for r in use))
    alt=[r for r in use if r['distinct_hit']!='']
    for subset in distinct.values():
        assert len({v['distinct_capacity'] for v in subset})==1
        over=int(sum(v['units'] for v in subset)>subset[0]['distinct_capacity'])
        assert all(v['distinct_conflict']==over for v in subset)
    sensitivity=dict(retained=len(alt),discarded=len(use)-len(alt),hits=distribution(alt,'distinct_hit'),
                     conflicts=sum(v['distinct_conflict'] for v in alt),
                     groups=sum(v[0]['distinct_conflict'] for v in distinct.values()))
    return dict(groups=dict(Counter(r['group'] for r in rows)),windows={k:distribution(use,k) for k in WINDOWS},
                changes=transitions,distinct_six_fields=sensitivity,
                over_capacity=dict(groups=len(conflicts),rows=sum(map(len,conflicts)),
                    first=conflicts[0] if conflicts else []))

def countercheck(db,rows):
    """Rebuild all lookups without the SQL join. Vary duplicate handling in both directions."""
    eligible={r['sheet_row']:r for r in rows if r['group']=='eligible'}
    cancelled=list(db.execute("SELECT id,buyer,sku,price,invoice,stamp,-units FROM main WHERE kind='C' AND reason='eligible' ORDER BY id"))
    keys={(b,k,p):defaultdict(list) for _,b,k,p,*_ in cancelled}
    for src in ('prior','main'):
        for i,b,k,p,inv,stamp,q in db.execute(f"SELECT id,buyer,sku,price,invoice,stamp,units FROM {src} WHERE buyer IS NOT NULL AND units>0 ORDER BY id"):
            if (b,k,p) not in keys or not inv.isascii() or not inv.isdigit() or src=='prior' and stamp>=CUTOFF:continue
            keys[b,k,p][src,inv].append((i,stamp,q))
    seen=set()
    claims=defaultdict(list)
    for i,b,k,p,inv,stamp,q in cancelled:
        v=eligible[i]
        matches=[]
        distinct=[]
        for (src,_),parts in keys[b,k,p].items():
            latest=max(s for _,s,_ in parts)
            if latest>=stamp:continue
            total=sum(n for _,_,n in parts)
            if total<q:continue
            age=datetime.fromisoformat(stamp)-datetime.fromisoformat(latest)
            matches.append((src,parts[0][0],total,age))
            alt=sum(n for _,n in {(s,n) for _,s,n in parts})
            if alt>=q:distinct.append((src,parts[0][0],alt))
        assert len(matches)==v['extended'] and sum(x[0]=='main' for x in matches)==v['main']
        assert all(sum(x[3]<=timedelta(days=d) for x in matches)==v['d'+str(d)] for d in [30,90])
        if len(matches)==1:
            assert matches[0][:3]==(v['unique_source'],v['unique_row'],v['capacity'])
        key=(b,k,p,inv,stamp,q)
        if key in seen:continue
        seen.add(key)
        v.update(distinct_hit=len(distinct),distinct_conflict=0)
        if len(distinct)==1:
            src,row,amount=distinct[0]
            v.update(distinct_source=src,distinct_row=row,distinct_capacity=amount)
            claims[src,row].append(v)
    for group in claims.values():
        if sum(v['units'] for v in group)>group[0]['distinct_capacity']:
            for v in group:v['distinct_conflict']=1

def analyze(db):
    db.execute('PRAGMA temp_store=MEMORY')
    sources={}
    for name,file,book,_ in SHEETS:
        digest,rows,sheet=db.execute('SELECT hash, rows, sheet FROM sources WHERE name=?',(name,)).fetchone()
        assert digest==CONTRACT['assets'][file][1]
        count,first,last=db.execute(f'SELECT COUNT(*),MIN(stamp),MAX(stamp) FROM {name}').fetchone()
        assert count==rows
        sources[name]=dict(archive=file,sha256=digest,book=book,sheet=sheet,rows=rows,first=first,last=last)
    assert sources['main']['rows']==541909 and sources['main']['first'][:10]==CUTOFF
    # Verify the common dates as multisets before using earlier records. No customer data exported.
    overlap=[]
    for table in ('main','prior'):
        overlap.append(Counter(db.execute(f"""SELECT invoice,sku,units,stamp,price,buyer FROM {table}
                        WHERE stamp >= ? AND stamp < '2010-12-10'""",(CUTOFF,))))
    assert overlap[0]==overlap[1] and overlap[0]
    assert db.execute("SELECT COUNT(*) FROM main WHERE kind='C' AND units>=0").fetchone()[0]==0
    # Keep every raw row, even identical entries. Validate multi-line invoice timestamps.
    db.execute("""CREATE TEMP TABLE sales AS
      SELECT src,MIN(id) AS first_row,invoice,buyer,sku,price,SUM(units) AS qty,MIN(stamp) AS start,MAX(stamp) AS issued
      FROM (SELECT 'main' AS src,* FROM main UNION ALL
            SELECT 'prior' AS src,* FROM prior WHERE stamp<?)
      WHERE kind='sale' AND units>0 AND buyer IS NOT NULL
      GROUP BY src,invoice,buyer,sku,price""",(CUTOFF,))
    db.execute('CREATE INDEX ix_sale ON sales(buyer,sku,price,issued)')
    candidates=defaultdict(list)
    for i,src,row,capacity,issued,d30,d90 in db.execute("""
        SELECT c.id,s.src,s.first_row,s.qty,s.issued,
               s.issued>=datetime(c.stamp,'-30 days'),s.issued>=datetime(c.stamp,'-90 days')
        FROM main c JOIN sales s ON s.buyer=c.buyer AND s.sku=c.sku AND s.price=c.price
             AND s.issued<c.stamp AND s.qty>=-c.units
        WHERE c.kind='C' AND c.reason='eligible' ORDER BY c.id,s.issued,s.first_row"""):
        candidates[i].append((src,row,capacity,issued,d30,d90))
    rows=[]
    claims=defaultdict(list)
    for i,group,quantity in db.execute("SELECT id,reason,-units FROM main WHERE kind='C' ORDER BY id"):
        v=dict.fromkeys(COLUMNS,'')
        v.update(sheet_row=i,group=group,units=quantity)
        if group=='eligible':
            hits=candidates[i]
            v.update(d30=sum(x[4] for x in hits),d90=sum(x[5] for x in hits),
                     main=sum(x[0]=='main' for x in hits),extended=len(hits),overbooked=0)
            if len(hits)==1:
                src,row,qty=hits[0][:3]
                v.update(unique_source=src,unique_row=row,capacity=qty)
                claims[src,row].append(v)
        rows.append(v)
    for group in claims.values():
        if sum(v['units'] for v in group)>group[0]['capacity']:
            for v in group:v['overbooked']=1
    countercheck(db,rows)
    examples={}
    for v in rows:
        if v['group']!='eligible':continue
        label=('capacity' if v['overbooked'] else 'older_match' if not v['main'] and v['extended']==1
               else 'more_choices' if v['d30']==1 and v['extended']==2 else 'no_match' if not v['extended'] else None)
        if 'capacity' in examples and label=='capacity' and v['unique_row']==examples['capacity']['candidates'][0]['row'] and v['unique_source']==examples['capacity']['candidates'][0]['source']:
            label='capacity_again'
        if not label or label in examples:continue
        i=v['sheet_row']
        sku,when=db.execute('SELECT sku,stamp FROM main WHERE id=?',(i,)).fetchone()
        examples[label]=dict(row=i,sku=sku,day=when[:10],units=v['units'],candidate_count=v['extended'],
                 candidates=[dict(source=s,row=r,qty=q,day=t[:10]) for s,r,q,t,*_ in candidates[i][:4]])
    ids=[examples[label]['row'] for label in ('capacity','capacity_again')]
    assert db.execute('SELECT COUNT(DISTINCT invoice) FROM main WHERE id IN (?,?)',ids).fetchone()[0]==2
    count=lambda query:db.execute(query).fetchone()[0]
    raw=dict(c_rows=len(rows),invoices=count("SELECT count(distinct invoice) FROM main WHERE kind='C'"),
             outside_c_negative=count("SELECT count(*) FROM main WHERE kind!='C' AND units<0"),
             missing_buyer=count("SELECT count(*) FROM main WHERE buyer IS NULL"),
             eligible_invoices=count("SELECT count(distinct invoice) FROM main WHERE kind='C' AND reason='eligible'"),
             time_split=dict(db.execute("SELECT src,count(*) FROM sales WHERE start!=issued GROUP BY src")),
             overlap_matched=overlap[0].total(),prior_excluded=count(f"SELECT count(*) FROM prior WHERE stamp>='{CUTOFF}'"),
             prior_sales=count(f"SELECT count(*) FROM prior WHERE stamp<'{CUTOFF}' AND kind='sale' AND units>0 AND buyer IS NOT NULL"))
    out=StringIO(newline='')
    writer=csv.DictWriter(out,fieldnames=COLUMNS,lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    blob=out.getvalue().encode('ascii')
    report=dict(sources=sources,credit=CONTRACT['retail']['credit'],license=CONTRACT['retail']['license'],
                raw=raw,counts=summarize(rows),examples=examples,ledger_sha256=sha(blob),
                code=sha(Path(__file__).read_bytes()),contract=sha(PLAN.read_bytes()))
    return {'retail.csv':blob,'retail.json':(json.dumps(report,indent=2,ensure_ascii=False)+'\n').encode()}

def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['fetch','ingest','preview','save','recheck'])
    args=p.parse_args()
    if args.mode=='fetch':return assets(True)
    if args.mode in ('ingest','recheck'):
        ingest()
        if args.mode=='ingest':return
    db=sqlite3.connect(SQL.as_uri()+'?mode=ro',uri=True)
    try:result=analyze(db)
    finally:db.close()
    print(result['retail.json'].decode())
    for name,blob in result.items():
        dest=OUT/name
        if args.mode=='recheck' or args.mode=='save' and dest.exists():
            assert dest.read_bytes()==blob, name
        elif args.mode=='save':
            with dest.open('xb') as stream:stream.write(blob)

if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    main()
