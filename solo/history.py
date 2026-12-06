"""Port GitHistory's bare, host-owned object store and CAS restore to Solo snapshots.

Git plumbing never checks out or runs candidate files/config. SQLite is the
publication pointer; a crash may leave unreachable publication records in Git,
but never advances the conversation's work copy without the final transaction.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import uuid

from .sandbox import ToolError, docker_env, run_process
from .worker import safe_name


class GitHistory:
    def __init__(self, root):
        self.root = Path(root) / 'git-history'

    def git(self, repo, *args, data=None, cap=5*1024*1024):
        exe = shutil.which('git')
        if not exe:
            raise ToolError('需要 Git 才能保存或查看交付版本',code='git_unavailable')
        null = os.devnull
        env = {**docker_env(), 'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':null,
               'GIT_CONFIG_SYSTEM':null,'GIT_ATTR_NOSYSTEM':'1','GIT_LITERAL_PATHSPECS':'1',
               'GIT_TERMINAL_PROMPT':'0','GIT_NO_REPLACE_OBJECTS':'1'}
        try:
            rc, out, length = run_process([exe,'--git-dir',str(repo),'-c','core.hooksPath='+null,
                                          '-c','core.attributesFile='+null,'-c','core.quotePath=false',*args],data,env=env,timeout=22,cap=cap)
        except TimeoutError:
            raise ToolError('隔离 Git 操作超时',code='git_unavailable') from None
        if rc or length>cap:
            raise ToolError('隔离 Git 操作失败或输出超限',code='git_unavailable')
        return out

    def repo(self, workspace, conversation, create=False):
        key=hashlib.sha256((conversation+'\0'+workspace).encode()).hexdigest()
        path=self.root/key
        if not path.exists() and create:
            path.mkdir(parents=True,exist_ok=True)
            self.git(path,'init','--bare','--template=','--object-format=sha1')
        if not (path/'objects').is_dir():
            raise ToolError('隔离 Git 仓不可用',code='git_unavailable')
        return path

    def capture(self, workspace, conversation, turn, base, files, head=None, matching=False):
        repo=self.repo(workspace,conversation,True)
        changes=[]
        # fast-import does one bounded host call per tree rather than one process per file.
        def commit(items, parent, label):
            ref='refs/solo/'+uuid.uuid4().hex
            data=bytearray(f'commit {ref}\ncommitter AgentHarness Solo <local@agentharness.invalid> 1700000000 +0000\n'.encode())
            title=f'{turn} {label}'.encode()
            data.extend(b'data %d\n'%len(title)+title+b'\n')
            if parent:data.extend(b'from '+parent.encode()+b'\n')
            data.extend(b'deleteall\n')
            for path, raw in sorted(items.items()):
                if not safe_name(path):raise ValueError('非法 Git 路径')
                data.extend(b'M 100644 inline "'+path.encode()+b'"\ndata %d\n'%len(raw)+raw+b'\n')
            self.git(repo,'fast-import','--quiet',data=bytes(data),cap=16384)
            return self.git(repo,'rev-parse','--verify',ref,cap=128).strip().decode('ascii')
        before=head if matching and head else commit(base,head,'baseline')
        after=commit(files,before,'delivery')
        for path in sorted(base.keys()|files.keys()):
            if base.get(path)!=files.get(path):
                changes.append({'path':path,'change':'added' if path not in base else 'deleted' if path not in files else 'modified'})
        return before,after,changes

    def verify_tree(self, workspace, conversation, commit, files):
        if not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('非法 Git 版本')
        repo=self.repo(workspace,conversation)
        tree=self.git(repo,'ls-tree','-rz','--full-tree',commit)
        expected={('100644 blob '+hashlib.sha1(b'blob %d\0'%len(raw)+raw).hexdigest()+'\t'+path).encode()
                  for path,raw in files.items()}
        if set(tree.split(b'\0')[:-1])!=expected:
            raise ToolError('Git 树与安全检查点不一致，未回退',code='git_unavailable')

    def show(self, workspace, conversation, before, after, path, mode, change):
        if not safe_name(path) or mode not in {'diff','before','after'} or any(
                not re.fullmatch('[0-9a-f]{40}',ident) for ident in (before,after)):
            raise ValueError('非法 Git 预览请求')
        repo=self.repo(workspace,conversation)
        if mode=='diff':
            raw=self.git(repo,'diff','--no-ext-diff','--no-textconv','--no-color','--full-index',before,after,'--',path)
        elif (mode,change) in {('before','added'),('after','deleted')}:
            return {'text':'','absent':True}
        else:
            raw=self.git(repo,'cat-file','blob',(before if mode=='before' else after)+':'+path)
        try:
            if mode!='diff' and b'\0' in raw:return {'text':'','binary':True}
            return {'text':raw.decode('utf-8')}
        except UnicodeDecodeError:
            return {'text':'','binary':True}
