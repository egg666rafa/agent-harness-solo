from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit,parse_qs,quote

from .ledger import LEGACY_CHAT, Ledger,dumps
from .provider import MODEL,Responses
from .runtime import Engine
from .sandbox import ToolError
from .worker import safe_name,MAX_FILE

ROOT=Path(__file__).resolve().parent.parent
HEX=re.compile('[0-9a-f]{32}')
RASTER={'.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.gif':'image/gif','.webp':'image/webp'}


def chat_id(value):
    if not isinstance(value,str) or not HEX.fullmatch(value):raise ValueError('无效的对话或项目编号')
    return value


@contextmanager
def lock_state(root):
    root.mkdir(parents=True,exist_ok=True)
    with (root/'server.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise SystemExit('这个 Solo 账本已被另一个服务使用。') from None
        yield


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='Solo/1.0'

    def setup(self):
        super().setup();self.connection.settimeout(10)

    def log_message(self,*_args):pass

    @property
    def engine(self):return self.server.engine

    def common(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header('Cache-Control','no-store')

    def send(self,data,code=200,kind='application/json; charset=UTF-8',**headers):
        if kind.startswith('application/json'):data=dumps(data).encode()
        self.send_response(code);self.common();self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(data)))
        for name,value in headers.items():self.send_header(name.replace('_','-'),value)
        self.end_headers();self.wfile.write(data)

    def authorized(self,mutation=False):
        host=self.headers.get('Host','')
        if host not in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}:
            return False
        origin=self.headers.get('Origin')
        if origin and origin!='http://'+host:return False
        if self.headers.get('Sec-Fetch-Site')=='cross-site':return False
        key=self.headers.get('X-Solo-CSRF','')
        return not mutation or (bool(origin) and hmac.compare_digest(key.encode(),self.server.csrf.encode()))

    def do_GET(self):
        if not self.authorized():return self.send({'error':'仅允许本机同源访问'},403)
        request=urlsplit(self.path);path=request.path
        try:
            if path=='/api/state':
                chat=chat_id(parse_qs(request.query).get('conversation',[LEGACY_CHAT])[0])
                db=self.engine.db
                turns=db.turns(conversation=chat)
                for turn in turns:
                    if turn['artifact']:turn['files']=db.files(turn['id'])
                    if version:=db.version(turn['id'],include_baseline=False):
                        turn['version']=dict(before=version[2],after=version[3],changes=version[4],current=version[5]==turn['id'])
                settings=db.settings();navigation=db.navigation()
                context=self.engine.context_usage(chat,settings) if any(c['id']==chat for c in navigation['conversations']) else None
                return self.send(dict(settings=settings,usage=db.usage(),turns=turns,active=db.active_turn(),
                                      conversation=chat,context=context,run_controls=True,model=MODEL,csrf=self.server.csrf,**navigation))
            match=re.fullmatch(r'/api/turns/([0-9a-f]{32})/version',path)
            if match:
                query=parse_qs(request.query);name=query.get('path',[''])[0];mode=query.get('mode',['diff'])[0]
                version=self.engine.db.version(match[1],include_baseline=False)
                change=next((item['change'] for item in version[4] if item['path']==name),None) if version else None
                if not change:return self.send({'error':'此轮没有该路径的 Git 差异'},404)
                workspace,chat,before,after,*_=version
                return self.send(self.engine.git.show(workspace,chat,before,after,name,mode,change))
            match=re.fullmatch(r'/api/turns/([0-9a-f]{32})/file',path)
            if match:
                name=parse_qs(request.query).get('path',[''])[0]
                if not safe_name(name):return self.send({'error':'无效交付文件路径'},400)
                raw=self.engine.db.file(match[1],name)
                if raw is None:return self.send({'error':'找不到此轮交付的文件'},404)
                if parse_qs(request.query).get('download')==['1']:
                    return self.send(raw,kind='application/octet-stream',Content_Disposition="attachment; filename*=UTF-8''"+quote(name.rsplit('/',1)[-1],safe=''))
                suffix=Path(name).suffix.lower()
                if suffix in RASTER:return self.send(dict(kind='image',mime=RASTER[suffix],data=base64.b64encode(raw).decode('ascii')))
                if b'\0' not in raw:
                    try:text=raw.decode('utf-8-sig')
                    except UnicodeError:pass
                    else:return self.send(dict(kind='markdown' if suffix in ('.md','.markdown') else 'text',text=text))
                return self.send(dict(kind='download'))
            match=re.fullmatch(r'/api/turns/([0-9a-f]{32})/(events|artifact)',path)
            if match:
                ident,kind=match.groups()
                if kind=='artifact':
                    blob=self.engine.db.blob(ident)
                    return self.send(blob,kind='application/zip',Content_Disposition=f'attachment; filename="solo-{ident[:8]}.zip"') if blob else self.send({'error':'没有交付文件'},404)
                since=parse_qs(request.query).get('after',['0'])[0]
                last=self.headers.get('Last-Event-ID','0')
                if not all(re.fullmatch(r'[0-9]{1,12}',n) for n in (since,last)):
                    return self.send({'error':'无效事件游标'},400)
                return self.stream(ident,max(int(since),int(last)))
            if path=='/' or re.fullmatch(r'/assets/[a-zA-Z0-9._-]+',path):
                file=self.server.assets/('index.html' if path=='/' else path.lstrip('/'))
                if file.is_file():return self.send(file.read_bytes(),kind=mimetypes.guess_type(file)[0] or 'application/octet-stream')
            return self.send({'error':'页面不存在；若刚克隆，请先构建 frontend'},404)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError,TimeoutError):self.close_connection=True
        except (ValueError,ToolError) as exc:self.send({'error':str(exc)},400)

    def stream(self,ident,since):
        self.send_response(200);self.common();self.send_header('Content-Type','text/event-stream; charset=UTF-8')
        self.send_header('Connection','close');self.end_headers();self.close_connection=True
        heartbeat=0.0
        while True:
            rows=self.engine.db.events(ident,since,public=True)
            for e in rows:
                since=e['seq']
                if e['kind']=='approval' and self.engine.pending(ident)!=e['approval']:continue
                self.wfile.write(f'id: {since}\ndata: {dumps(e)}\n\n'.encode());self.wfile.flush()
                if e['kind']=='done':return
            if len(rows)>=100:continue
            with self.engine.lock:active=self.engine.active
            if not active or active.id!=ident:
                # The terminal row may have committed between the read and the active-turn check.
                if self.engine.db.events(ident,since,public=True):continue
                self.wfile.write(b'event: closed\ndata: {}\n\n');self.wfile.flush();return
            if time.monotonic()-heartbeat>=8:
                self.wfile.write(b': ready\n\n');self.wfile.flush();heartbeat=time.monotonic()
            time.sleep(.15)

    def body(self):
        n=int(self.headers.get('Content-Length','-1'))
        if self.headers.get('Transfer-Encoding') or not 0<n<=6*1024*1024 or self.headers.get_content_type()!='application/json':
            self.close_connection=True;raise ValueError('请求内容类型或大小不受支持')
        data=json.loads(self.rfile.read(n))
        if not isinstance(data,dict):raise ValueError('需要 JSON 对象')
        return data

    def do_POST(self):
        if not self.authorized(True):
            self.close_connection=True
            return self.send({'error':'请求未通过本机同源校验'},403)
        try:
            path=urlsplit(self.path).path;data=self.body()
            if path=='/api/settings':return self.send(dict(settings=self.engine.db.settings(data),usage=self.engine.db.usage()))
            if path=='/api/projects':
                if set(data)!={'name','folder'} or not all(isinstance(v,str) for v in data.values()):raise ValueError('项目字段不正确')
                project=self.engine.add_project(data['name'],data['folder'].strip())
                return self.send(dict(id=project),201)
            if path=='/api/conversations':
                if set(data)!={'project'}:raise ValueError('对话字段不正确')
                project=data['project']
                return self.send(dict(id=self.engine.db.conversation(None if project is None else chat_id(project))),201)
            if path=='/api/turns':
                if not {'text','files'}<=set(data)<={'text','files','conversation','delivery'}:raise ValueError('请求字段不正确')
                chat=chat_id(data.get('conversation',LEGACY_CHAT))
                text=data['text'];files=data['files']
                if not isinstance(text,str) or len(text.encode('utf-8'))>18000 or '\x00' in text or not isinstance(files,list) or len(files)>8 or not (text.strip() or files):
                    raise ValueError('需要正文或附件（附件最多 8 个，正文最多 18 KiB）')
                attachments={}
                for item in files:
                    if not isinstance(item,dict) or set(item)!={'name','data'}:raise ValueError('附件格式不正确')
                    n,b=item['name'],item['data']
                    if not safe_name(n) or '/' in n or n.casefold() in {p.casefold() for p in attachments} or not isinstance(b,str) or len(b)>700000:
                        raise ValueError('附件名无效、重复或附件超过 512 KiB')
                    try: content=base64.b64decode(b,validate=True)
                    except (ValueError,TypeError):raise ValueError('附件编码失败') from None
                    if len(content)>MAX_FILE:raise ValueError('单附件最多 512 KiB')
                    attachments[n]=content
                turn=self.engine.submit(text.strip(),attachments,chat,delivery=data.get('delivery'))
                return self.send(dict(id=turn),201)
            match=re.fullmatch(r'/api/turns/([0-9a-f]{32})/(recover|rollback)',path)
            if match:
                ident,action=match.groups()
                if action=='recover':
                    if data:raise ValueError('续跑不接受其他字段')
                    return self.send({'id':self.engine.recover(ident)},202)
                if set(data)!={'expected'} or not isinstance(data['expected'],str) or not re.fullmatch('[0-9a-f]{40}',data['expected']):
                    raise ValueError('需要确认当前 Git 版本')
                return self.send({'restored':self.engine.rollback(ident,data['expected'])})
            match=re.fullmatch(r'/api/turns/([0-9a-f]{32})/(cancel|approval|pause|resume|insert|append)',path)
            if match:
                turn,action=match.groups()
                if action=='approval':
                    aid=data.get('approval');allow=data.get('allow')
                    if not isinstance(aid,str) or not HEX.fullmatch(aid) or type(allow) is not bool:raise ValueError('审批参数无效')
                    ok=self.engine.vote(turn,aid,allow)
                elif action in ('insert','append'):
                    text=data.get('text')
                    fields={'text','delivery'} if action=='insert' else {'text'}
                    if not {'text'}<=set(data)<=fields or not isinstance(text,str) or not text.strip() or len(text.encode('utf-8'))>2048 or '\x00' in text:
                        raise ValueError('请输入补充要求（最多 2 KiB）')
                    ok=self.engine.control(turn,action,text.strip(),delivery=data.get('delivery'))
                else:
                    if data:raise ValueError('操作不接受其他字段')
                    ok=self.engine.control(turn,action)
                return self.send({'ok':True}) if ok else self.send({'error':'任务状态已变更，或补充要求已达上限'},409)
            self.send({'error':'接口不存在'},404)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError,TimeoutError):self.close_connection=True
        except (json.JSONDecodeError,UnicodeError,RecursionError):self.send({'error':'请求数据格式无效'},400)
        except (ValueError,ToolError) as exc:self.send({'error':str(exc)},400)
        except OSError:self.send({'error':'文件夹不存在、不可访问或无效'},400)


def server(engine,port=0,assets=None):
    app=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    app.engine=engine;app.csrf=secrets.token_urlsafe(32);app.assets=Path(assets or ROOT/'frontend'/'dist')
    return app


def main():
    parser=argparse.ArgumentParser(description='AgentHarness Solo · loopback only')
    parser.add_argument('--port',type=int,default=8798)
    parser.add_argument('--state',type=Path,default=ROOT/'.state')
    # Explicit alternate host is deliberately not supported; this server has no account login.
    parser.add_argument('--config',type=Path,default=Path('config.local.example.json'))
    args=parser.parse_args()
    if not (ROOT/'frontend'/'dist'/'index.html').is_file():raise SystemExit('先在 frontend 执行 npm ci 与 npm run build。')
    model=Responses(args.config)
    with lock_state(args.state.resolve()):
        db=Ledger(args.state.resolve()); engine=Engine(db,model,excluded=(args.config.resolve().parent,ROOT))
        with server(engine,args.port) as app:
            print(f'AgentHarness Solo · http://127.0.0.1:{app.server_port} · {MODEL} · independent SQLite',flush=True)
            try:app.serve_forever()
            except KeyboardInterrupt:
                with engine.lock:active=engine.active
                if active:engine.cancel(active.id)
                if engine.worker:engine.worker.join(timeout=45)


if __name__=='__main__':main()
