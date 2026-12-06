"""Trusted filesystem operations, run inside the Docker work sandbox."""
import ast
import base64
import difflib
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

ROOT = Path('/work')
MAX_FILE = 512 * 1024
MAX_TOTAL = 4 * 1024 * 1024
PRIVATE = {'.git','.env','.ssh','.aws','.codex','.state','.npmrc','.pypirc','.netrc','secrets','node_modules','__pycache__'}


def safe_name(name):
    return (isinstance(name,str) and 0 < len(name) <= 240 and all(
        p and p not in {'.','..'} and len(p) <= 120 and p[-1] not in ' .' and not any(
            ord(c) < 32 or c in '\\:<>|?*"' for c in p) and p.casefold() not in PRIVATE
        and not p.casefold().startswith(('.env.', 'config.local.'))
        and p.split('.')[0].upper() not in {'CON','PRN','AUX','NUL',*(f'{a}{i}' for a in ('COM','LPT') for i in range(1,10))}
        and not p.casefold().endswith(('.key','.pem','.pfx','.p12')) for p in name.split('/')))


def path_for(name):
    if not safe_name(name):
        raise ValueError('需要沙盒内相对路径；拒绝保留名和越界路径')
    current = ROOT
    for part in name.split('/'):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError('不跟随符号链接或特殊文件')
    return current


def read(path, limit=MAX_FILE):
    # The Linux sandbox has no host mounts; O_NOFOLLOW also avoids final-component races.
    fd = os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('仅允许普通文件')
        data=stream.read(limit+1)
    if len(data)>limit:
        raise ValueError('文件超过读取上限')
    return data


def files():
    for folder, dirs, names in os.walk(ROOT,followlinks=False):
        dirs[:] = sorted(d for d in dirs if safe_name(d) and not (Path(folder)/d).is_symlink())
        for n in sorted(names):
            p=Path(folder)/n
            name=p.relative_to(ROOT).as_posix()
            if safe_name(name) and stat.S_ISREG(p.lstat().st_mode):
                yield name,p


def parse_python(text):
    """Grammar-only diagnostic; never executes or imports candidate code."""
    try:
        ast.parse(text, filename='<candidate>')
    except SyntaxError as exc:
        return {'status':'syntax_error','line':exc.lineno,'column':exc.offset,'message':str(exc.msg)[:200]}
    except (ValueError, RecursionError, MemoryError):
        return {'status':'unavailable'}
    return {'status':'parsed'}


def edit_diagnostic(path, before, after, creating):
    if not path.casefold().endswith('.py'):
        return {'scope':'none','change':'unsupported'}
    old={'status':'not_applicable'} if creating else parse_python(before)
    new=parse_python(after)
    if 'unavailable' in (old['status'],new['status']):change='unknown'
    elif new['status']=='parsed':change='fixed' if old['status']=='syntax_error' else 'clean'
    elif old['status']=='syntax_error':change='preexisting' if old==new else 'changed_error'
    else:change='introduced'
    return {'scope':'python_ast','change':change,'before':old,'after':new,'advisory':True}


def act(action, p):
    if action=='seed':
        for name, encoded in p.items():
            dest=path_for(name)
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(base64.b64decode(encoded,validate=True))
        return {'seeded':len(p)}
    if action in ('manifest','export'):
        entries={}; total=0
        for name, file in files():
            if len(entries)>=300:
                raise ValueError('沙盒文件超过 300 个，无法安全交付')
            data=read(file)
            total+=len(data)
            if total>MAX_TOTAL:
                raise ValueError('沙盒内容超过 4 MiB，无法安全交付')
            entries[name]=(base64.b64encode(data).decode() if action=='export' else hashlib.sha256(data).hexdigest())
        return entries
    if action=='read_range':
        lines=read(path_for(p['path'])).decode('utf-8').splitlines()
        start=p['start_line']; count=p['line_count']; chunk=lines[start-1:start-1+count]
        return dict(path=p['path'],start_line=start,total_lines=len(lines),returned_lines=len(chunk),
                    next_start_line=start+len(chunk) if chunk and start+len(chunk)<=len(lines) else None,
                    text='\n'.join(chunk))
    if action=='search_code':
        hits=[]; scanned=0; size=0; skipped=0; clipped=0; reason=None
        for name, file in files():
            if scanned>=300:
                reason='file_limit';break
            scanned+=1
            try:
                data=read(file); size+=len(data)
                if size>MAX_TOTAL:
                    reason='byte_limit';break
                lines=data.decode('utf-8').splitlines()
            except (ValueError,UnicodeError):
                skipped+=1;continue
            for i,line in enumerate(lines,1):
                if p['query'].casefold() in line.casefold():
                    hits.append(dict(path=name,line=i,text=line[:500]))
                    if len(line)>500:clipped+=1
                    if len(hits)>=p['limit']:
                        reason='hit_limit';break
            if reason:break
        return dict(matches=hits,limited=reason is not None,limit_reason=reason,
                    scanned_files=scanned,read_bytes=size,skipped_files=skipped,clipped_matches=clipped)
    if action=='edit_patch':
        dest=path_for(p['path']); before=''
        if p['operation']=='create':
            if p['old'] or dest.exists():
                raise ValueError('create 要求文件不存在且 old 为空')
            after=p['new']
        else:
            before=read(dest).decode('utf-8')
            if not p['old'] or before.count(p['old'])!=1:
                raise ValueError('old 必须在文件中精确且唯一出现；请先读当前文件')
            after=before.replace(p['old'],p['new'],1)
        data=after.encode('utf-8')
        if len(data)>MAX_FILE:
            raise ValueError('写入文件超过 512 KiB')
        diagnostic=edit_diagnostic(p['path'],before,after,p['operation']=='create')
        dest.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(dest,os.O_WRONLY | os.O_NOFOLLOW | (os.O_EXCL | os.O_CREAT if p['operation']=='create' else os.O_NONBLOCK))
        with os.fdopen(fd,'wb') as out:
            if not stat.S_ISREG(os.fstat(out.fileno()).st_mode):
                raise ValueError('仅可编辑普通文件')
            out.truncate(0);out.write(data)
        return dict(path=p['path'],sha256=hashlib.sha256(data).hexdigest(),diagnostic=diagnostic,diff='\n'.join(difflib.unified_diff(
            before.splitlines(),after.splitlines(),fromfile=p['path'],tofile=p['path'],lineterm='')))
    raise ValueError('未知文件操作')


if __name__=='__main__':
    try:
        result=act(sys.argv[1],json.load(sys.stdin))
        print(json.dumps({'ok':True,'result':result},ensure_ascii=False))
    except (ValueError,OSError) as exc:
        print(json.dumps({'ok':False,'error':str(exc)},ensure_ascii=False))
