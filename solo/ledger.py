from __future__ import annotations

import io
import json
import sqlite3
import time
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


LEGACY_CHAT = '0' * 32

POLICIES = ('auto_sandbox', 'strict_approval', 'readonly_only')
LIMITS = {'compact_at': (2048, 64000), 'max_output': (256, 16384), 'daily_tokens': (1, 100000000)}


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def validate_settings(data):
    if not isinstance(data, dict) or set(data) != {'policy', 'workspace', 'sandbox_root', *LIMITS}:
        raise ValueError('设置字段不完整')
    if data['policy'] not in POLICIES:
        raise ValueError('未知审批策略')
    for key, (low, high) in LIMITS.items():
        if type(data[key]) is not int or not low <= data[key] <= high:
            raise ValueError(f'{key} 必须在 {low}–{high} 之间')
    for key in ('workspace', 'sandbox_root'):
        raw = data[key]
        if not isinstance(raw, str) or len(raw) > 350 or (not raw and key != 'workspace'):
            raise ValueError('请选择绝对本地文件夹路径')
        if not raw:
            continue
        local_folder(raw)
    return data


def local_folder(raw):
    if not isinstance(raw,str) or not raw or len(raw)>350 or any(ord(ch)<32 for ch in raw):
        raise ValueError('请选择绝对本地文件夹路径')
    path = Path(raw)
    if not path.is_absolute() or path.anchor.startswith(('\\\\', '//')) or '..' in path.parts:
        raise ValueError('请选择绝对本地文件夹路径')
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part.stat(follow_symlinks=False), 'st_file_attributes', 0) & 1024:
            raise ValueError('不接受符号链接或重解析目录')
    if not path.is_dir():
        raise ValueError('请选择已经存在的文件夹')
    return path.resolve()


class Ledger:
    def __init__(self, root, day=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / 'staging'
        staging.mkdir(exist_ok=True)
        # The application is local to the operator; its billing day is Asia/Shanghai.
        self.day = day or (lambda: datetime.now(timezone(timedelta(hours=8))).date().isoformat())
        self.path = self.root / 'solo.sqlite3'
        self.defaults = dict(policy='auto_sandbox', workspace='', sandbox_root=str(staging.resolve()),
                             compact_at=24000, max_output=8192, daily_tokens=200000)
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT);
                CREATE TABLE IF NOT EXISTS turns(id TEXT PRIMARY KEY, created REAL, user TEXT, attachments TEXT,
                    settings TEXT, state TEXT, reply TEXT DEFAULT '', artifact BLOB, snapshot BLOB, workspace TEXT, summary TEXT);
                CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL, created REAL);
                CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, project TEXT, title TEXT NOT NULL, updated REAL);
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, turn TEXT, kind TEXT, payload TEXT);
                CREATE INDEX IF NOT EXISTS events_by_turn ON events(turn,seq);
                CREATE TABLE IF NOT EXISTS refs(id TEXT PRIMARY KEY, turn TEXT, body TEXT);
                CREATE TABLE IF NOT EXISTS usage(id TEXT PRIMARY KEY, turn TEXT, day TEXT, kind TEXT, reserved INTEGER,
                    input INTEGER, output INTEGER, state TEXT);
                CREATE INDEX IF NOT EXISTS usage_by_day ON usage(day);
                CREATE TABLE IF NOT EXISTS git_versions(turn TEXT PRIMARY KEY, before_id TEXT NOT NULL,
                    after_id TEXT NOT NULL, changed TEXT NOT NULL, baseline BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS git_heads(workspace TEXT, conversation TEXT, commit_id TEXT NOT NULL,
                    token TEXT NOT NULL, snapshot BLOB NOT NULL, PRIMARY KEY(workspace,conversation));
                CREATE TABLE IF NOT EXISTS effects(seq INTEGER PRIMARY KEY AUTOINCREMENT, turn TEXT NOT NULL,
                    call TEXT NOT NULL, tool TEXT NOT NULL, state TEXT NOT NULL, volatile INTEGER NOT NULL,
                    detail TEXT NOT NULL, UNIQUE(turn,call));
                CREATE TABLE IF NOT EXISTS recoveries(turn TEXT PRIMARY KEY, watermark INTEGER NOT NULL,
                    event_seq INTEGER NOT NULL, data TEXT NOT NULL, files BLOB, seed BLOB, original BLOB);
            ''')
            if 'conversation' not in {r[1] for r in c.execute('PRAGMA table_info(turns)')}:
                c.execute(f"ALTER TABLE turns ADD COLUMN conversation TEXT NOT NULL DEFAULT '{LEGACY_CHAT}'")
            c.execute('CREATE INDEX IF NOT EXISTS turns_by_conversation ON turns(conversation,created)')
            c.execute("INSERT OR IGNORE INTO conversations VALUES(?,NULL,'历史对话',?)", (LEGACY_CHAT,time.time()))
            c.execute("UPDATE usage SET state='unknown' WHERE state='reserved'")
            unfinished = c.execute("SELECT id FROM turns WHERE state='running'").fetchall()
            for (turn,) in unfinished:
                c.execute("UPDATE turns SET state='interrupted' WHERE id=?", (turn,))
                for seq,call,tool,state in c.execute("SELECT seq,call,tool,state FROM effects WHERE turn=? AND state IN ('prepared','dispatched')",(turn,)).fetchall():
                    result='not_started' if state=='prepared' else 'unknown'
                    c.execute('UPDATE effects SET state=? WHERE seq=?',(result,seq))
                    self._event(c,turn,'trace.effect_reconciled',dict(call=call,tool=tool,state=result))
                if c.execute("SELECT 1 FROM events WHERE turn=? AND kind='trace.run_start' LIMIT 1",(turn,)).fetchone():
                    self._event(c,turn,'trace.run_result',dict(state='interrupted',review_priority='high',
                                                               error='service_restart',auto_replayed=False))
                self._event(c,turn,'done',dict(state='interrupted',message='服务重启，本轮没有自动重放'))

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.path, timeout=10)
        try:
            c.execute('PRAGMA synchronous=FULL')
            with c:
                yield c
        finally:
            c.close()

    def settings(self, new=None):
        with self.db() as c:
            if new is not None:
                c.execute('INSERT OR REPLACE INTO settings VALUES(1,?)', (dumps(validate_settings(new)),))
            row = c.execute('SELECT value FROM settings WHERE id=1').fetchone()
            return json.loads(row[0]) if row else self.defaults.copy()

    def navigation(self):
        with self.db() as c:
            projects=[dict(id=i,name=n,folder=f) for i,n,f in c.execute('SELECT id,name,folder FROM projects ORDER BY created,id')]
            chats=[dict(id=i,project=p,title=t) for i,p,t in c.execute('SELECT id,project,title FROM conversations ORDER BY updated DESC,id')]
            return dict(projects=projects,conversations=chats)

    def project(self, name, folder):
        name=' '.join(name.split()) if isinstance(name,str) else ''
        if not 1<=len(name)<=80 or any(ord(ch)<32 for ch in name):raise ValueError('项目名称需要 1–80 个字符')
        ident=uuid.uuid4().hex
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            if folder and c.execute('SELECT 1 FROM projects WHERE lower(folder)=lower(?)',(folder,)).fetchone():
                raise ValueError('这个目录已经接入项目')
            c.execute('INSERT INTO projects VALUES(?,?,?,?)',(ident,name,folder,time.time()))
        return ident

    def conversation(self, project=None):
        ident=uuid.uuid4().hex
        with self.db() as c:
            if project and not c.execute('SELECT 1 FROM projects WHERE id=?',(project,)).fetchone():raise ValueError('项目不存在')
            c.execute("INSERT INTO conversations VALUES(?,?,'新对话',?)",(ident,project,time.time()))
        return ident

    def source(self, conversation, default):
        with self.db() as c:
            row=c.execute('SELECT conversations.project,projects.folder FROM conversations LEFT JOIN projects ON project=projects.id '
                          'WHERE conversations.id=?',(conversation,)).fetchone()
        if not row:raise ValueError('对话不存在')
        return row[1] if row[0] else default

    def start(self, turn, user, names, settings, conversation=LEGACY_CHAT, trace=None):
        with self.db() as c:
            self._start(c,turn,user,names,settings,conversation,trace)

    def _start(self,c,turn,user,names,settings,conversation,trace):
        title=' '.join(user.split())[:48] or (names[0][:48] if names else '新对话')
        c.execute("""UPDATE conversations SET updated=?,title=CASE WHEN title='新对话' AND
            NOT EXISTS(SELECT 1 FROM turns WHERE conversation=?) THEN ? ELSE title END WHERE id=?""",
                  (time.time(),conversation,title,conversation))
        c.execute('INSERT INTO turns(id,created,user,attachments,settings,state,workspace,conversation) VALUES(?,?,?,?,?,?,?,?)',
                  (turn,time.time(),user,dumps(names),dumps(settings),'running',settings['workspace'],conversation))
        if trace is not None:self._event(c,turn,'trace.run_start',trace)

    @staticmethod
    def _event(c,turn,kind,value):
        c.execute('INSERT INTO events(turn,kind,payload) VALUES(?,?,?)',(turn,kind,dumps(dict(at=time.time(),**value))))

    def event(self, turn, kind, value):
        with self.db() as c:
            self._event(c,turn,kind,value)

    def finish(self, turn, state, reply='', artifact=None, snapshot=None, summary=None, message='', *, evidence=None, next_run=None, version=None):
        with self.db() as c:
            c.execute('UPDATE turns SET state=?,reply=?,artifact=?,snapshot=?,summary=? WHERE id=?',
                      (state, reply, artifact, snapshot, summary, turn))
            if state=='completed' and version is not None:
                workspace,conversation,before,after,changes,base=version
                c.execute('INSERT INTO git_versions VALUES(?,?,?,?,?)',(turn,before,after,dumps(changes),base))
                c.execute('REPLACE INTO git_heads VALUES(?,?,?,?,?)',(workspace,conversation,after,turn,snapshot))
                self._event(c,turn,'trace.git_published',dict(before=before,after=after,changes=changes))
            if evidence is not None:self._event(c,turn,'trace.run_result',evidence)
            c.execute('DELETE FROM recoveries WHERE turn=?',(turn,))
            if next_run is not None:self._start(c,*next_run)
            self._event(c,turn,'done',dict(state=state,reply=reply,artifact=bool(artifact),message=message,
                                         next_turn=next_run[0] if next_run else None))

    def turns(self, limit=80, conversation=LEGACY_CHAT):
        with self.db() as c:
            rows=c.execute("""SELECT turns.id,user,attachments,state,reply,artifact IS NOT NULL,
                (SELECT json_extract(payload,'$.message') FROM events WHERE turn=turns.id AND kind='done' ORDER BY seq DESC LIMIT 1)
                ,(SELECT json_group_array(json(item.payload)) FROM
                    (SELECT payload FROM events WHERE turn=turns.id AND kind='requirement' ORDER BY seq) item)
                ,(SELECT json_group_array(json(item.payload)) FROM
                    (SELECT payload FROM events WHERE turn=turns.id AND kind='tool_progress' ORDER BY seq) item)
                ,(SELECT json_group_array(json(item.payload)) FROM
                    (SELECT payload FROM events WHERE turn=turns.id AND kind='assistant_segment' ORDER BY seq) item)
                ,(SELECT json_extract(payload,'$.delivery') FROM events WHERE turn=turns.id AND kind='trace.run_result' ORDER BY seq DESC LIMIT 1)
                FROM turns WHERE conversation=? ORDER BY created DESC LIMIT ?""",(conversation,limit)).fetchall()
        return [dict(id=r[0],user=r[1],attachments=json.loads(r[2]),state=r[3],reply=r[4],artifact=bool(r[5]),message=r[6],requirements=json.loads(r[7]),progress=json.loads(r[8]),segments=json.loads(r[9]),delivery=json.loads(r[10]) if r[10] else None)
                for r in reversed(rows)]

    def active_turn(self):
        with self.db() as c:
            row=c.execute("SELECT id,conversation FROM turns WHERE state='running' LIMIT 1").fetchone()
            return dict(id=row[0],conversation=row[1]) if row else None

    def context(self, workspace, conversation=LEGACY_CHAT):
        # Unfinished turns contribute user intent, not assistant output or a checkpoint.
        with self.db() as c:
            rows=c.execute("""SELECT user,CASE WHEN state='completed' THEN reply END,
                CASE WHEN state='completed' THEN summary END,state,
                (SELECT json_group_array(json_extract(item.payload,'$.text')) FROM
                    (SELECT payload FROM events WHERE turn=turns.id AND kind='requirement'
                     AND json_extract(payload,'$.state')='applied' ORDER BY seq) item)
                FROM turns WHERE state IN ('completed','stopped','failed','interrupted') AND workspace=? AND conversation=?
                AND rowid>=COALESCE((SELECT MAX(rowid) FROM turns WHERE state='completed' AND workspace=? AND conversation=? AND summary IS NOT NULL),0)
                ORDER BY rowid""", (workspace,conversation,workspace,conversation)).fetchall()
        return [('\n\n'.join([user,*json.loads(inserts)]),reply,summary,state) for user,reply,summary,state,inserts in rows]

    def events(self, turn, since, *, public=False):
        with self.db() as c:
            scope=""" AND kind NOT GLOB 'trace.*' AND (kind!='done' OR seq>COALESCE(
                (SELECT MAX(seq) FROM events r WHERE r.turn=events.turn AND r.kind='trace.resume'),0))""" if public else ''
            rows = c.execute('SELECT seq,kind,payload FROM events WHERE turn=? AND seq>?'+scope+' ORDER BY seq LIMIT 100', (turn,since))
            return [dict(seq=r[0],kind=r[1],**json.loads(r[2])) for r in rows]

    def blob(self, turn):
        with self.db() as c:
            row = c.execute("SELECT artifact FROM turns WHERE id=? AND state='completed'", (turn,)).fetchone()
            return row[0] if row else None

    def files(self, turn):
        blob=self.blob(turn)
        if not blob:return []
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            return sorted((dict(path=i.filename,size=i.file_size) for i in archive.infolist() if not i.is_dir()),
                          key=lambda x:x['path'].casefold())

    def file(self, turn, path):
        blob=self.blob(turn)
        if not blob:return None
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            try:entry=archive.getinfo(path)
            except KeyError:return None
            if entry.is_dir() or entry.file_size>512*1024:return None
            return archive.read(entry)

    def previous_snapshot(self, workspace, conversation=LEGACY_CHAT):
        with self.db() as c:
            head=c.execute('SELECT snapshot FROM git_heads WHERE workspace=? AND conversation=?',(workspace,conversation)).fetchone()
            if head:return head[0]
            row = c.execute("SELECT snapshot FROM turns WHERE workspace=? AND state='completed' AND snapshot IS NOT NULL AND conversation=? "
                            'ORDER BY created DESC LIMIT 1', (workspace,conversation)).fetchone()
            return row[0] if row else None

    def git_head(self, workspace, conversation, *, include_snapshot=True):
        cols='commit_id,token,snapshot' if include_snapshot else 'commit_id,token'
        with self.db() as c:
            return c.execute(f'SELECT {cols} FROM git_heads WHERE workspace=? AND conversation=?',
                             (workspace,conversation)).fetchone()

    def was_rolled_back(self, workspace, conversation):
        with self.db() as c:
            return c.execute('''SELECT 1 FROM git_heads h LEFT JOIN git_versions v ON h.token=v.turn
                WHERE h.workspace=? AND h.conversation=? AND v.turn IS NULL''',(workspace,conversation)).fetchone() is not None

    def version(self, turn, *, include_baseline=True):
        baseline='v.baseline' if include_baseline else 'NULL'
        with self.db() as c:
            row=c.execute(f"""SELECT t.workspace,t.conversation,v.before_id,v.after_id,v.changed,h.token,{baseline}
                FROM git_versions v JOIN turns t ON t.id=v.turn LEFT JOIN git_heads h
                ON h.workspace=t.workspace AND h.conversation=t.conversation WHERE v.turn=? AND t.state='completed'""",(turn,)).fetchone()
        return (*row[:4],json.loads(row[4]),row[5],row[6]) if row else None

    def rollback(self, turn, expected):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute("""SELECT t.workspace,t.conversation,v.before_id,v.baseline FROM git_versions v JOIN turns t
                ON t.id=v.turn JOIN git_heads h ON h.workspace=t.workspace AND h.conversation=t.conversation
                WHERE v.turn=? AND t.state='completed' AND v.after_id=? AND h.token=? AND h.commit_id=?""",
                (turn,expected,turn,expected)).fetchone()
            if not row:raise ValueError('当前安全检查点已经变化，请重新查看差异')
            workspace,conversation,commit,blob=row
            c.execute('UPDATE git_heads SET commit_id=?,token=?,snapshot=? WHERE workspace=? AND conversation=?',
                      (commit,uuid.uuid4().hex,blob,workspace,conversation))
            self._event(c,turn,'trace.git_rollback',dict(previous=expected,restored=commit))
            return commit

    def effect(self, turn, call, tool, state, detail=None, *, volatile=False):
        previous={'dispatched':'prepared','completed':'dispatched','unknown':'dispatched'}
        with self.db() as c:
            if state=='prepared':
                c.execute('INSERT INTO effects(turn,call,tool,state,volatile,detail) VALUES(?,?,?,?,?,?)',
                          (turn,call,tool,state,int(volatile),dumps(detail)))
            elif c.execute('UPDATE effects SET state=?,detail=? WHERE turn=? AND call=? AND state=?',
                           (state,dumps(detail),turn,call,previous[state])).rowcount!=1:
                raise RuntimeError('Invalid effect transition')
            self._event(c,turn,'trace.effect',dict(call=call,tool=tool,state=state,detail=detail))
            if state=='dispatched':self._event(c,turn,'trace.tool_dispatch',dict(call=call,tool=tool,**detail))

    def save_recovery(self,turn,data,files,seed,original):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            mark=c.execute('SELECT COALESCE(MAX(seq),0) FROM effects WHERE turn=?',(turn,)).fetchone()[0]
            event=c.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE turn=?',(turn,)).fetchone()[0]
            c.execute('REPLACE INTO recoveries VALUES(?,?,?,?,?,?,?)',(turn,mark,event,dumps(data),files,seed,original))

    def begin_recovery(self,turn):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute("""SELECT t.user,t.settings,t.conversation,r.watermark,r.event_seq,r.data,r.files,r.seed,r.original,t.workspace
                FROM turns t JOIN recoveries r ON r.turn=t.id WHERE t.id=? AND t.state='interrupted'
                AND NOT EXISTS(SELECT 1 FROM turns later WHERE later.conversation=t.conversation AND later.rowid>t.rowid)""",(turn,)).fetchone()
            if not row:raise ValueError('没有可续跑的最近安全检查点')
            user,settings,chat,mark,event,data,files,seed,original,workspace=row
            data=json.loads(data)
            head=c.execute('SELECT token FROM git_heads WHERE workspace=? AND conversation=?',(workspace,chat)).fetchone()
            if data['head']!=(head[0] if head else None):raise ValueError('隔离版本已变化，不能续跑')
            bad=c.execute("""SELECT 1 FROM effects WHERE turn=? AND (state IN ('unknown','dispatched','prepared')
                OR (state='completed' AND (volatile=1 OR seq>?))) LIMIT 1""",(turn,mark)).fetchone()
            extra=c.execute("""SELECT 1 FROM events WHERE turn=? AND kind='requirement'
                AND (seq>? OR json_extract(payload,'$.mode')='append') LIMIT 1""",(turn,event)).fetchone()
            if bad or extra:raise ValueError('存在未知/未检查点副作用或待处理要求，不能安全续跑')
            cfg=json.loads(settings);validate_settings(cfg)
            used=c.execute("""SELECT COALESCE(SUM(u.output),0),COALESCE(SUM(CASE WHEN u.state!='reported' THEN
                json_extract(e.payload,'$.max_output') ELSE 0 END),0),
                COALESCE(MAX(json_extract(e.payload,'$.step')),0) FROM usage u LEFT JOIN events e
                ON e.turn=u.turn AND e.kind='trace.model_start' AND json_extract(e.payload,'$.call')=u.id WHERE u.turn=?""",(turn,)).fetchone()
            # A crash between budget reservation and trace start has no provider dispatch.
            data.update(out=used[0],uncertain_out=used[1],step=max(data['step'],used[2]))
            data['seen']=sorted(set(data['seen'])|{r[0] for r in c.execute('SELECT call FROM effects WHERE turn=?',(turn,))})
            data['model_retries']=c.execute("SELECT count(*) FROM events WHERE turn=? AND kind='trace.model_start' AND json_extract(payload,'$.retry_of') IS NOT NULL",(turn,)).fetchone()[0]
            c.execute("UPDATE turns SET state='running' WHERE id=?",(turn,))
            self._event(c,turn,'trace.resume',dict(checkpoint_step=data['step'],automatic=False))
            return user,cfg,chat,data,files,seed,original

    def spill(self, turn, body):
        ref = uuid.uuid4().hex
        with self.db() as c:
            c.execute('INSERT INTO refs VALUES(?,?,?)', (ref,turn,body))
        return ref

    def page(self, turn, ref, start, limit, workspace=None, conversation=LEGACY_CHAT):
        with self.db() as c:
            row = c.execute("""SELECT substr(refs.body,?,?),length(refs.body) FROM refs LEFT JOIN turns
                            ON turns.id=refs.turn WHERE refs.id=? AND
                            (refs.turn=? OR (turns.state='completed' AND turns.workspace=? AND turns.conversation=?))""",
                            (start + 1,limit,ref,turn,workspace,conversation)).fetchone()
        if row is None:
            raise ValueError('没有本轮的这个输出引用')
        return dict(ref=ref, offset=start, text=row[0], total=row[1],
                    next_offset=start+len(row[0]) if start+len(row[0]) < row[1] else None)

    def _usage(self, c, day):
        n, held, unknown = c.execute('''SELECT COALESCE(SUM(CASE WHEN state='reported' THEN input+output ELSE 0 END),0),
          COALESCE(SUM(CASE WHEN state!='reported' THEN reserved ELSE 0 END),0),
          COUNT(CASE WHEN state='unknown' THEN 1 END) FROM usage WHERE day=?''', (day,)).fetchone()
        return dict(day=day, reported=n, held=held, unknown=unknown)

    def usage(self):
        with self.db() as c:
            return self._usage(c,self.day())

    def reserve(self, turn, kind, amount, ceiling):
        day, ident = self.day(), uuid.uuid4().hex
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            usage = self._usage(c,day)
            if usage['reported'] + usage['held'] + amount > ceiling:
                return None
            c.execute("INSERT INTO usage(id,turn,day,kind,reserved,state) VALUES(?,?,?,?,?,'reserved')",
                      (ident,turn,day,kind,amount))
        return ident

    def reconcile(self, ident, usage):
        with self.db() as c:
            if usage is None:
                c.execute("UPDATE usage SET state='unknown' WHERE id=? AND state='reserved'", (ident,))
            else:
                c.execute("UPDATE usage SET state='reported',input=?,output=? WHERE id=? AND state='reserved'", (*usage,ident))
