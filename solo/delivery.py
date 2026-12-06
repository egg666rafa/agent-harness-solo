"""Freeze explicit user delivery requirements; check actual downloadable bytes."""
import hashlib

from .behavior import freeze_behavior, protected
from .ledger import dumps
from .worker import safe_name


def freeze_delivery(declaration,version):
    if not isinstance(declaration,dict) or not {'files'} <= set(declaration) <= {'files','behavior','write_paths'}:
        raise ValueError('交付契约需要 files 列表')
    files=declaration['files']
    if not isinstance(files,list) or not 1<=len(files)<=8:
        raise ValueError('交付契约需要 1–8 个文件')
    normalized=[];seen=set()
    for row in files:
        if not isinstance(row,dict) or not {'path'}<=set(row)<={'path','contains'} or not safe_name(row['path']):
            raise ValueError('交付契约需要安全的相对文件路径')
        path=row['path'];contains=row.get('contains',[])
        if path.casefold() in seen or not isinstance(contains,list) or len(contains)>8 or not all(
                isinstance(text,str) and 0<len(text)<=256 and text.strip() and '\0' not in text for text in contains):
            raise ValueError('交付路径不能重复；每文件最多 8 条非空文本检查')
        seen.add(path.casefold());normalized.append(dict(path=path,contains=list(contains)))
    spec=dict(schema='solo-delivery-v1',version=version,files=normalized)
    scope=declaration.get('write_paths',[row['path'] for row in normalized])
    if not isinstance(scope,list) or not 1<=len(scope)<=32 or any(not safe_name(path) or protected(path) for path in scope):
        raise ValueError('写前白名单需要 1–32 个安全文件，不允许修改测试或 CI')
    if len({path.casefold() for path in scope})!=len(scope) or not {row['path'] for row in normalized}<=set(scope):
        raise ValueError('写前白名单路径不能重复，并须包含必交文件')
    spec['write_paths']=scope[:]
    if 'behavior' in declaration:spec['behavior']=freeze_behavior(declaration['behavior'])
    try:raw=dumps(spec).encode('utf-8')
    except UnicodeEncodeError:raise ValueError('交付契约必须为有效 UTF-8') from None
    if len(raw)>65536:raise ValueError('交付契约最多 64 KiB')
    return dict(id=hashlib.sha256(raw).hexdigest(),**spec)


def check_delivery(contract,delta):
    checks=[]
    for row in contract['files']:
        path=row['path'];data=delta.get(path)
        check=dict(path=path,status='missing_artifact')
        if data is not None:
            missing=[i+1 for i,text in enumerate(row['contains']) if text.encode('utf-8') not in data]
            check.update(status='delivery_content_mismatch' if missing else 'pass',bytes=len(data),
                         sha256=hashlib.sha256(data).hexdigest(),missing_text_checks=missing)
        checks.append(check)
    codes={c['status'] for c in checks}
    issue=next((code for code in ('missing_artifact','delivery_content_mismatch') if code in codes),None)
    return dict(contract_id=contract['id'],version=contract['version'],verification_scope='declared_artifacts',status='fail' if issue else 'pass',
                failure_code=issue,checks=checks)
