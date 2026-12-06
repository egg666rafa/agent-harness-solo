from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import zipfile

from .worker import MAX_FILE, MAX_TOTAL, safe_name

IMAGE = 'python:3.12-slim'
LABEL = 'org.agentharness.solo'
WORKER = Path(__file__).with_name('worker.py').read_text(encoding='utf-8-sig')
TEXT = {'.txt','.md','.json','.jsonl','.toml','.yaml','.yml','.ini','.cfg','.csv','.tsv','.py','.js','.mjs','.cjs',
        '.ts','.tsx','.jsx','.html','.css','.svg','.sh','.ps1','.sql','.go','.rs','.c','.cpp','.h','.java','.xml','.vue'}


class ToolError(Exception):
    def __init__(self,message,*,code=None):
        super().__init__(message);self.code=code


class Stopped(Exception):
    pass


def docker_env():
    keys={'path','pathext','systemroot','windir','comspec','home','userprofile','appdata','localappdata','programdata','temp','tmp'}
    return {k:v for k,v in os.environ.items() if k.casefold() in keys}


def run_process(args, data=None, *, env, timeout, stop=None, cap=512*1024, cwd=None):
    kwargs={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
    proc=subprocess.Popen(args,stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,cwd=cwd,**kwargs)
    head=bytearray(); tail=bytearray(); state={'total':0}
    def drain():
        with proc.stdout as pipe:
            for chunk in iter(lambda:pipe.read1(8192),b''):
                state['total']+=len(chunk)
                keep=max(0,cap-len(head));head.extend(chunk[:keep])
                remaining=chunk[keep:]
                if remaining:
                    tail.extend(remaining);del tail[:-4096]
    def supply():
        try:
            with proc.stdin as pipe:
                pipe.write(data)
        except (BrokenPipeError,OSError):
            pass
    reader=threading.Thread(target=drain,daemon=True);reader.start()
    if data is not None:
        threading.Thread(target=supply,daemon=True).start()
    deadline=time.monotonic()+timeout
    try:
        while proc.poll() is None:
            if stop is not None and stop.wait(.05):
                raise Stopped()
            if time.monotonic()>=deadline:
                raise TimeoutError()
            if stop is None: time.sleep(.025)
        if stop is not None and stop.is_set():
            raise Stopped()
    finally:
        if proc.poll() is None:
            proc.kill();proc.wait(timeout=4)
        reader.join(timeout=4)
    if reader.is_alive():
        raise ToolError('隔离管道未关闭')
    if tail:
        omitted=state['total']-len(head)-len(tail)
        if omitted:
            head.extend(f'\n[捕获硬上限，省略 {omitted} 字节]\n'.encode())
        head.extend(tail)
    return proc.returncode, bytes(head), state['total']


def ensure(data):
    if len(data)>300 or sum(map(len,data.values()))>MAX_TOTAL or any(
            not safe_name(p) or len(b)>MAX_FILE for p,b in data.items()) or len(set(p.casefold() for p in data))!=len(data):
        raise ToolError('工作副本超过 300 个文件 / 4 MiB、路径冲突或含无效路径')
    return data


def seed_workspace(raw, stop, excluded=()):
    if not raw: return {}
    src=Path(raw)
    if src == Path(src.anchor):
        raise ToolError('默认工作区不能是磁盘根目录')
    def regular(p):
        i=p.lstat()
        return not stat.S_ISLNK(i.st_mode) and not (getattr(i,'st_file_attributes',0)&1024)
    if any(not regular(p) for p in (src,*src.parents)) or not src.is_dir():
        raise ToolError('工作区不是普通本地目录')
    deny=tuple(Path(p).resolve() for p in excluded)
    if any(src.resolve().is_relative_to(path) for path in deny):
        raise ToolError('不能将账本、临时区或私有配置目录作为工作区')
    data={}; total=0; visited=0
    for folder, dirs, files in os.walk(src,followlinks=False):
        if stop.is_set(): raise Stopped()
        root=Path(folder)
        dirs[:]=sorted(d for d in dirs if not d.startswith('.') and safe_name(d) and regular(root/d)
                        and (root/d).resolve() not in deny)
        visited+=len(files)+1
        if visited>5000: raise ToolError('工作区过大，请选择更小的项目目录')
        for name in sorted(files):
            p=root/name; rel=p.relative_to(src).as_posix()
            if not name.startswith('.') and safe_name(rel) and p.suffix.lower() in TEXT and regular(p) and p.is_file():
                with p.open('rb') as file: b=file.read(MAX_FILE+1)
                if len(b)>MAX_FILE: raise ToolError('工作区含超过 512 KiB 的受支持文件')
                try: b.decode('utf-8-sig')
                except UnicodeDecodeError: continue
                total+=len(b)
                if len(data)>=300 or total>MAX_TOTAL: raise ToolError('默认工作区超过 300 个文件或 4 MiB')
                data[rel]=b
    return ensure(data)


def pack(data):
    with io.BytesIO() as buf:
        with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as archive:
            for path,value in sorted(data.items()): archive.writestr(path,value)
        return buf.getvalue()


def unpack(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return ensure({name:archive.read(name) for name in archive.namelist()})


def hashes(files):
    return {p:hashlib.sha256(v).hexdigest() for p,v in files.items()}


def local_docker_host():
    return 'npipe:////./pipe/dockerDesktopLinuxEngine' if os.name=='nt' else 'unix:///var/run/docker.sock'


class DockerSandbox:
    def __init__(self, settings, owner, turn, stop, seed, host=None, *, image=IMAGE):
        self.stop=stop;self.name=f'ah-solo-{owner}-{turn[:12]}';self.owner=owner
        self.host=host or local_docker_host()
        self.exe=shutil.which('docker'); self.temp=None;self.ready=False;self.attempted=False
        if not self.exe:
            raise ToolError('Docker 不可用；没有回退到宿主命令',code='sandbox_unavailable')
        try:
            self.temp=tempfile.TemporaryDirectory(prefix='ah-solo-',dir=settings['sandbox_root'])
            self.cwd=Path(self.temp.name)
            (self.cwd/'config.json').write_text('{}',encoding='utf-8')
            self.attempted=True
            rc,out,_=self.command('run','--detach','--rm','--pull=never','--name',self.name,'--label',f'{LABEL}={owner}',
                '--network=none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges',
                '--pids-limit=64','--memory=192m','--memory-swap=192m','--cpus=1','--ulimit','nofile=256:256',
                '--ulimit','core=0:0','--ipc=none','--user=65532:65532','--workdir=/work',
                '--tmpfs=/work:rw,nosuid,nodev,exec,size=32m,uid=65532,gid=65532,mode=0700',
                '--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700',
                '--env=HOME=/tmp','--env=PYTHONDONTWRITEBYTECODE=1','--log-driver=none',
                image,'sleep','600',timeout=20,cap=16000)
            if rc: raise ToolError('无法启动隔离容器；检查 Docker Desktop 与本地 python:3.12-slim 镜像',code='sandbox_unavailable')
            self.ready=True
            if seed:
                self.fs('seed',{p:base64.b64encode(v).decode() for p,v in ensure(seed).items()})
        except BaseException:
            self.close()
            raise

    def command(self,*args,data=None,timeout=12,cap=512*1024,cleanup=False):
        return run_process([self.exe,'--config',str(self.cwd),'--host',self.host,*args],data,
                           env=docker_env(),timeout=timeout,stop=None if cleanup else self.stop,cap=cap,cwd=self.cwd)

    def close(self):
        try:
            if self.attempted:
                rc,out,_=self.command('rm','-f',self.name,timeout=12,cap=8000,cleanup=True)
                if rc and b'No such container' not in out:
                    raise ToolError('隔离容器未确认清理，请检查 Docker Desktop',code='sandbox_cleanup_unconfirmed')
        finally:
            self.attempted=False;self.ready=False
            if self.temp:
                self.temp.cleanup();self.temp=None

    def fs(self, action, payload):
        try:
            rc,out,n=self.command('exec','-i',self.name,'python','-I','-X','utf8','-c',WORKER,action,
                                   data=json.dumps(payload,ensure_ascii=True).encode(),cap=7*1024*1024,timeout=18)
        except TimeoutError:
            self.close();raise ToolError('文件操作超时，隔离沙盒已销毁') from None
        if rc or n>7*1024*1024:
            raise ToolError('隔离文件操作未完成或超过传输上限')
        try: result=json.loads(out)
        except (ValueError,UnicodeError): raise ToolError('隔离文件操作返回无效回执') from None
        if not result['ok']: raise ToolError(str(result['error'])[:500])
        return result['result']

    def bash(self, script):
        try:
            rc,out,n=self.command('exec','-i',self.name,'bash','--noprofile','--norc','-s',
                                  data=script.encode('utf-8'),timeout=30)
        except TimeoutError:
            self.close();raise ToolError('命令超过 30 秒，隔离沙盒已销毁') from None
        return dict(exit_code=rc,output=out.decode('utf-8','replace'),capture_limited=n>512*1024+4096,
                    source_bytes=n,captured_output_bytes=len(out))

    def verify_json(self, entry, data):
        try:
            return self.command('exec','-i',self.name,'python','-E','-s','-X','utf8',f'/work/{entry}',
                                data=data,timeout=10,cap=8192)
        except TimeoutError:
            return 124,b'',0

    def export(self):
        return ensure({name:base64.b64decode(value,validate=True) for name,value in self.fs('export',{}).items()})
