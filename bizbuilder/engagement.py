"""Optional engagement signals and private Hub bridge; no core state writes."""
from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import hmac
import secrets
import unicodedata
import json
import math
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
import uuid
from typing import Any

from fastapi import Request

SCHEMA_VERSION = 1
MAX_ROWS = 20_000
MAX_GAP_S = 90
STAGES = ('define','discover','collect','assemble','fit','execute','monitor')
MAX_OUTBOX = 10_000
POLL_S = 15
OWNER_TTL_S = 60
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS objects(kind TEXT NOT NULL,id TEXT NOT NULL,data TEXT NOT NULL,
 observed_at REAL NOT NULL,PRIMARY KEY(kind,id));
CREATE TABLE IF NOT EXISTS seen_events(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activity_sessions(id TEXT PRIMARY KEY,sequence INTEGER NOT NULL,seen_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS activity_outbox(id TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actor_hints(task_id TEXT PRIMARY KEY,actor TEXT NOT NULL,seen_at REAL NOT NULL);
"""
BASE_FIELDS = {
    'businesses': ('id', 'stage', 'status'),
    'tasks': ('id', 'list', 'status', 'created_by', 'created_at'),
    'runs': ('id', 'kind', 'status', 'created_at'),
    'fits': ('id', 'status'),
    'trades': ('id', 'status'),
    'usage': ('id', 'cost_usd'),
    'collectors': ('id','business_id','status','every_minutes','last_at','last_exit','failures'),
    'schedule_versions': ('id','business_id','doc'),
    'menus': ('id','business_id','status','trigger','created_at','closed_at','expires_at','fit_id','trade_id'),
}
OPTIONAL_FIELDS = {
    'businesses': ('started','next_cycle_at','updated_at','market_id','run_on','meta'),
    'tasks': ('business_id', 'answered_by', 'owner', 'updated_at'),
    'runs': ('business_id', 'started_at', 'ended_at'),
    'fits': ('engine','submitted_at','updated_at','business_id'),
    'trades': ('created_at', 'updated_at', 'settled_at', 'realized_pnl', 'capital'),
    'usage': (),
    'collectors': (),
    'schedule_versions': (),
    'menus': (),
}
DURATION_NAMES = {'working':'working_seconds','questions':'waiting_question_seconds',
                  'data':'waiting_data_seconds','scheduled':'scheduled_wait_seconds',
                  'infrastructure':'infrastructure_wait_seconds','paused':'paused_seconds'}
COUNT_NAMES = {'working':'businesses_working','questions':'businesses_waiting_questions',
               'data':'businesses_waiting_data','scheduled':'businesses_scheduled_wait',
               'infrastructure':'businesses_infrastructure_wait','paused':'businesses_paused'}


def env_on(name: str) -> bool:
    value = os.environ.get(name)
    if value is None and name in ('HCB_ENGAGEMENT','HCB_ACHIEVEMENTS'):
        from . import config
        return config.EDITION == 'cloud'
    return (value or 'off').strip().lower() in ('1','on','true','yes')


def flag(name: str) -> bool:
    if not env_on(name):
        return False
    control=os.environ.get('HCB_ENGAGEMENT_CONTROL_FILE')
    if not control:
        return True
    try:
        with Path(control).open('rb') as handle:
            raw=handle.read(4097)
        if len(raw)>4096:
            return False
        data=json.loads(raw)
        field='instrumentation' if name=='HCB_ENGAGEMENT' else 'presentation'
        return isinstance(data,dict) and data.get(field) is True
    except (OSError,ValueError,TypeError):
        return False


def finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and abs(value) <= 1e12 else None


def _opaque(value: Any) -> str:
    return hashlib.sha256(str(value).encode()).hexdigest()[:32]


class CoreReader:
    """One bounded read-only snapshot per poll."""
    def __init__(self, path: Path, vault_salt: bytes | None = None):
        self.path = Path(path)
        self.vault_salt=vault_salt
        self.c = self.ident = self.plan = None
        self.deadline = 0.0

    def close(self):
        if self.c is not None:
            with contextlib.suppress(sqlite3.Error):
                self.c.close()
        self.c = self.ident = self.plan = None

    def connect(self):
        try:
            st=os.stat(self.path)
            ident=(st.st_dev,st.st_ino)
        except OSError:
            ident=None
        if self.c is not None and ident!=self.ident:
            self.close()
        if self.c is None:
            c=sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.15,check_same_thread=False)
            try:
                c.row_factory = sqlite3.Row
                c.execute('PRAGMA query_only=ON')
                c.set_progress_handler(lambda: int(time.monotonic() > self.deadline), 1000)
                c.create_function('engagement_vault_slot',1,self.vault_slot,deterministic=True)
            except BaseException:
                c.close()
                raise
            self.c, self.ident = c, ident
        return self.c

    def plan_for(self, c):
        """{table: fields} plus the optional sources, rebuilt only when the core's schema changed."""
        version=c.execute('PRAGMA schema_version').fetchall()[0][0]
        if self.plan and self.plan['version']==version:
            return self.plan
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        cols_of=lambda table: {r[1] for r in c.execute(f'PRAGMA table_info("{table}")').fetchall()} if table in names else set()
        fields={}
        for table, required in BASE_FIELDS.items():
            cols=cols_of(table)
            if set(required) <= cols:
                fields[table]=[*required, *(x for x in OPTIONAL_FIELDS[table] if x in cols)]
        try:
            narrow=c.execute("SELECT json_quote(json_extract('{\"a\":1}','$.a'))").fetchall()[0][0]=='1'
        except sqlite3.OperationalError as error:
            if 'no such function' not in str(error):
                raise
            narrow=False
        self.plan=dict(version=version,fields=fields,json=narrow,settings='settings' in names,
                       vault={'id','name','kind','created_at','updated_at'} <= cols_of('vault'),
                       events={'id','kind','text','data','ts','business_id'} <= cols_of('events'))
        return self.plan

    def vault_slot(self,value):
        if not self.vault_salt or not isinstance(value,str):
            return None
        normalized=unicodedata.normalize("NFKC",value).strip().casefold()
        if not normalized or normalized.startswith("__"):
            return None
        return hmac.new(self.vault_salt,normalized.encode(),hashlib.sha256).hexdigest()

    @staticmethod
    def select(table, fields, narrow):
        """The SELECT of one table."""
        fit="typeof({0})='text' AND length({0})<=65536"
        raw=f"CASE WHEN {fit} AND NOT json_valid({{0}}) THEN {{0}} END AS {{0}}"
        if narrow and table=='schedule_versions':
            runs=("CASE WHEN json_type(doc,'$.runs') IN ('true','false','null') THEN json_type(doc,'$.runs') "
                  "WHEN json_type(doc,'$.runs')='text' THEN '\"\"' "
                  "ELSE json_quote(json_extract(doc,'$.runs')) END")
            return (f"SELECT s.id AS id,s.business_id AS business_id,CASE WHEN {fit.format('doc')} AND json_valid(doc) "
                    f"THEN CASE WHEN json_type(doc)='object' AND json_type(doc,'$.runs') IS NOT NULL THEN {runs} END END AS runs,"
                    f"{raw.format('doc')} FROM \"schedule_versions\" s JOIN (SELECT business_id AS b,max(id) AS m "
                    "FROM \"schedule_versions\" GROUP BY business_id) n ON s.business_id IS n.b AND s.id=n.m LIMIT ?")
        selections=[]
        for x in fields:
            if narrow and x=='meta':
                selections+=[f"CASE WHEN {fit.format('meta')} AND json_valid(meta) THEN CASE WHEN json_type(meta)='object' "
                             "AND json_type(meta,'$.operating_since') IN ('integer','real') "
                             "THEN json_extract(meta,'$.operating_since') END END AS operating_since",raw.format('meta')]
            else:
                selections.append(f'substr("{x}",1,65537) AS "{x}"' if x in ('meta','doc') else '"'+x+'"')
        return 'SELECT ' + ','.join(selections) + f' FROM "{table}" LIMIT ?'

    def read(self, after_event_id: int = 0, after_vault_event_id: int = 0) -> tuple[dict[str, list[dict]], dict[str, set[str]], bool]:
        tables, columns = {}, {}
        self.deadline = time.monotonic() + .75
        try:
            c = self.connect()
            plan = self.plan_for(c)
            for table, fields in plan['fields'].items():
                if c.execute(f'SELECT count(*) FROM (SELECT 1 FROM "{table}" LIMIT ?)',(MAX_ROWS+1,)).fetchall()[0][0] > MAX_ROWS:
                    continue
                rows = [dict(r) for r in c.execute(self.select(table,fields,plan['json']),(MAX_ROWS+1,))]
                if len(rows) > MAX_ROWS:
                    continue
                tables[table] = rows
                columns[table] = set(fields)
            if plan['vault'] and self.vault_salt:
                rows=c.execute("SELECT id,kind,created_at,updated_at,engagement_vault_slot(name) AS slot_id FROM vault WHERE substr(name,1,2)!='__' LIMIT ?",(MAX_ROWS+1,)).fetchall()
                if len(rows)<=MAX_ROWS:
                    tables['vault_entries']=[dict(row) for row in rows]
                    columns['vault_entries']={'id','kind','created_at','updated_at','slot_id'}
            if plan['events']:
                rows=c.execute("SELECT id,ts,business_id,substr(data,1,512) AS data FROM events WHERE id>? AND kind='state' AND text='checklist' AND data IS NOT NULL ORDER BY id LIMIT 2000",(after_event_id,)).fetchall()
                tables['completion_events']=[dict(row) for row in rows]
                columns['completion_events']={'id','ts','business_id','data'}
                try:
                    rows=c.execute("""SELECT id,ts,
                        CASE WHEN json_valid(data) AND json_type(data,'$.entry_id')='integer'
                             THEN json_extract(data,'$.entry_id') END AS entry_id,
                        CASE WHEN json_valid(data) AND json_extract(data,'$.kind') IN ('login','api_key')
                             THEN json_extract(data,'$.kind') END AS kind,
                        CASE WHEN json_valid(data) AND json_extract(data,'$.completed_by')='human'
                             THEN 'human' END AS completed_by
                        FROM events WHERE id>? AND kind='state' AND text='vault'
                        ORDER BY id LIMIT 2000""",(after_vault_event_id,)).fetchall()
                    tables['vault_saves']=[dict(row) for row in rows]
                    columns['vault_saves']={'id','ts','entry_id','kind','completed_by'}
                except sqlite3.Error:
                    pass
            sharing = True
            if plan['settings']:
                try:
                    row = c.execute("SELECT value FROM settings WHERE key='telemetry'").fetchall()
                    if row:
                        sharing = json.loads(row[0][0]) not in (False, 0, 'off', 'false')
                except (sqlite3.Error, ValueError):
                    sharing = False
        except BaseException:
            self.close()
            raise
        return tables, columns, sharing


def state_kind(row: dict, now: float) -> str | None:
    status = row['status']
    if status in ('paused', 'archived', 'stopped'):
        return 'paused'
    if status == 'needs_user':
        return 'questions'
    if status in ('waiting_data', 'data_wait'):
        return 'data'
    if status in ('budget', 'limited', 'escalated', 'resources', 'resource_wait', 'infrastructure_wait', 'error'):
        return 'infrastructure'
    if status == 'running':
        nxt = finite(row.get('next_cycle_at'))
        return 'scheduled' if nxt and nxt > now else 'working'
    return None


def safe_doc(value):
    try:
        data=json.loads(value) if isinstance(value,str) and len(value)<=65_536 else {}
        return data if isinstance(data,dict) else {}
    except (ValueError,TypeError):
        return {}


def actor_of(value: Any) -> str:
    if value == 'the member':
        return 'human'
    if isinstance(value, str) and ('agent' in value.lower() or 'robot' in value.lower()):
        return 'robot'
    return 'assisted'


class Observer:
    def __init__(self, core_path: Path, state_path: Path, install_id: str | None = None, actions_available: bool = False):
        self.actions_available=actions_available
        self.reader = CoreReader(core_path)
        self.state_path = Path(state_path)
        core_path=Path(core_path)
        if self.state_path.resolve()==core_path.resolve() or (self.state_path.exists() and core_path.exists()
                and os.path.samefile(self.state_path,core_path)):
            raise ValueError('Engagement state must be separate from core state.')
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(self.state_path, timeout=.3)
        self.c.executescript(STATE_SCHEMA)
        os.chmod(self.state_path, 0o600)
        current = self.get('install_id')
        self.install_id = current or install_id or 'builder-' + uuid.uuid4().hex
        self.put('install_id', self.install_id)
        salt=self.get('vault_identity_salt')
        if salt is None:
            salt=secrets.token_hex(32)
            self.put('vault_identity_salt',salt)
        if not isinstance(salt,str) or not re.fullmatch('[0-9a-f]{64}',salt):
            raise ValueError('Invalid private slot identity salt.')
        self.reader.vault_salt=bytes.fromhex(salt)
        self.c.commit()

    def get(self, key, default=None):
        r = self.c.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, key, value):
        self.c.execute('INSERT OR REPLACE INTO state VALUES(?,?)', (key,json.dumps(value)))

    def add(self, key, amount):
        self.put(key, float(self.get(key,0)) + amount)

    def previous(self, kind, obj):
        row = self.c.execute('SELECT data,observed_at FROM objects WHERE kind=? AND id=?', (kind,obj)).fetchone()
        return (json.loads(row[0]), row[1]) if row else (None,0)

    def remember(self, kind, obj, data, now):
        self.c.execute('INSERT OR REPLACE INTO objects VALUES(?,?,?,?)', (kind,obj,json.dumps(data),now))

    def keep(self, kind, obj, data, now, old):
        if old != data:
            self.remember(kind, obj, data, now)

    def emit(self, kind, obj, now, actor='assisted', **extra):
        eid = _opaque(f'{self.install_id}:{kind}:{obj}:v1')
        if self.c.execute('SELECT 1 FROM seen_events WHERE id=?', (eid,)).fetchone():
            return False
        if self.c.execute('SELECT count(*) FROM outbox').fetchone()[0] >= MAX_OUTBOX:
            self.add('dropped_events',1)
            return False
        event = dict(id=eid,kind=kind,object_id=obj if kind in ('vault_login_added','vault_api_key_added') else _opaque(obj),occurred_at=now,actor=actor,evidence='reported',**extra)
        self.c.execute('INSERT INTO seen_events VALUES(?)', (eid,))
        self.c.execute('INSERT INTO outbox VALUES(?,?)', (eid,json.dumps(event)))
        return True

    def activity(self, session: str, sequence: int, elapsed: float, now: float):
        row = self.c.execute('SELECT sequence FROM activity_sessions WHERE id=?', (session,)).fetchone()
        if row and sequence <= row[0]:
            return
        last_end = float(self.get('active_end',now-elapsed))
        active = max(0, min(elapsed,now-last_end))
        self.add('active_seconds',active)
        window = _opaque(session+':'+str(sequence))
        actions = min(300,int(self.get('pending_actions',0)))
        payload = dict(install_id=self.install_id,window_id=window,started_at=now-elapsed,ended_at=now,
                       active_seconds=active,meaningful_actions=actions if self.actions_available else 0,
                       actions_available=self.actions_available)
        if self.c.execute('SELECT count(*) FROM activity_outbox').fetchone()[0] < 2000:
            self.c.execute('INSERT OR IGNORE INTO activity_outbox VALUES(?,?)',(window,json.dumps(payload)))
            self.put('pending_actions',max(0,int(self.get('pending_actions',0))-actions))
        self.put('active_end',max(last_end,now))
        self.c.execute('INSERT OR REPLACE INTO activity_sessions VALUES(?,?,?)', (session,sequence,now))
        self.c.execute('DELETE FROM activity_sessions WHERE seen_at<?', (now-86400,))
        self.c.commit()

    def human_action(self, task_id=None, now=None):
        now = now or time.time()
        self.add('meaningful_actions',1)
        self.add('pending_actions',1)
        self.add('interventions',1)
        self.put('last_human_action',now)
        if task_id is not None:
            self.c.execute('INSERT OR REPLACE INTO actor_hints VALUES(?,?,?)', (str(task_id),'human',now))
        self.c.execute('DELETE FROM actor_hints WHERE seen_at<?', (now-300,))
        self.c.commit()

    def poll(self, now: float | None = None) -> dict:
        now = now or time.time()
        tables, cols, sharing = self.reader.read(int(self.get('event_cursor',0)),int(self.get('vault_event_cursor',0)))
        current_tasks={str(r['id']):r for r in tables.get('tasks',[])}
        for event in tables.get('completion_events',[]):
            data=safe_doc(event['data'])
            task_id=data.get('task_id')
            task=current_tasks.get(str(task_id))
            matching=task and task['status']=='done' and str(task.get('business_id'))==str(event['business_id']) \
                and finite(task.get('updated_at')) is not None and abs(task['updated_at']-event['ts'])<=90
            if matching and data.get('completed_by')=='robot' and isinstance(task_id,int) and not isinstance(task_id,bool) and task_id>0:
                prior=self.c.execute('SELECT actor,seen_at FROM actor_hints WHERE task_id=?',(str(task_id),)).fetchone()
                if not prior or prior[0]!='human' or abs(prior[1]-event['ts'])>90:
                    self.c.execute('INSERT OR REPLACE INTO actor_hints VALUES(?,?,?)',(str(task_id),'robot',event['ts']))
            self.put('event_cursor',event['id'])
        metrics = {}
        available_before = set(self.get('available_tables',[]))
        live_answers = {}
        active_bids={str(r.get('business_id')) for r in tables.get('runs',[]) if r['status'] in ('queued','running') and r['kind']!='scheduler'}
        active_bids.update(str(r.get('business_id')) for r in tables.get('fits',[]) if r['status'] in ('grounding','queued','processing'))
        for table in sorted(tables,key=lambda name: (name != 'tasks',name)):
            rows = tables[table]
            baseline = table not in available_before
            if table == 'tasks':
                counts = dict(questions_answered=0,questions_human=0,questions_robot=0,questions_assisted=0,
                              tasks_human=0,tasks_robot=0,tasks_assisted=0)
                hints = dict(self.c.execute('SELECT task_id,actor FROM actor_hints WHERE seen_at>?',(now-90,)).fetchall())
                for row in rows:
                    obj = str(row['id']) + ':' + str(row['created_at'])
                    old, _ = self.previous('task', obj)
                    status = row['status']
                    hint = hints.get(str(row['id']))
                    actor = actor_of(row.get('answered_by'))
                    if actor == 'assisted' and old and old.get('status')==status and status in ('done','answered'):
                        actor=old.get('actor','assisted')
                    if actor == 'assisted' and hint is not None:
                        actor = hint
                    if row['list'] == 'question' and status == 'answered':
                        counts['questions_answered'] += 1
                        counts['questions_'+actor] += 1
                        if not baseline and (old is None or old['status'] != 'answered'):
                            if self.emit('question_answered',obj,now,actor):
                                bid = str(row.get('business_id') or '')
                                live_answers.setdefault(bid,[]).append(_opaque(obj))
                    if row['list'] == 'checklist' and row['created_by'] in ('agent','robot') and status == 'done':
                        counts['tasks_'+actor] += 1
                        if not baseline and (old is None or old['status'] != 'done'):
                            self.emit('task_completed',obj,now,actor)
                    self.keep('task',obj,{'status':status,'actor':actor if status in ('done','answered') else 'assisted'},now,old)
                if 'completion_events' not in tables:
                    counts.pop('tasks_robot',None)
                metrics.update(counts)
            elif table == 'businesses':
                counts = {v:0 for v in COUNT_NAMES.values()}
                counts['businesses_total'] = len(rows)
                for row in rows:
                    obj = str(row['id'])
                    old, at = self.previous('business',obj)
                    kind = state_kind(row,now)
                    if kind == 'scheduled' and obj in active_bids:
                        kind = 'working'
                    if kind:
                        counts[COUNT_NAMES[kind]] += 1
                    answered = list((old or {}).get('answered',[]))
                    if kind == 'questions' or (old and old.get('kind') == 'questions'):
                        answered += live_answers.get(obj,[])
                    if not baseline and old:
                        gap = now-at
                        if 0 <= gap <= MAX_GAP_S and old.get('kind') in DURATION_NAMES:
                            self.add(DURATION_NAMES[old['kind']],gap)
                        if old.get('stage') in STAGES and row['stage'] in STAGES and STAGES.index(row['stage']) > STAGES.index(old['stage']):
                            if self.emit('stage_completed',obj+':'+old['stage'],now,stage=old['stage']):
                                self.add('stage_completions',1)
                        if old.get('kind') == 'questions' and kind in ('working','scheduled') and answered:
                            if self.emit('blocker_resolved',obj+':'+answered[-1],now):
                                self.add('blockers_resolved',1)
                    if kind != 'questions':
                        answered = []
                    self.remember('business',obj,{'kind':kind,'stage':row['stage'],'answered':answered[-5:]},now)
                known_states=not any(state_kind(r,now) is None for r in rows)
                if not known_states:
                    counts = {'businesses_total':len(rows)}
                metrics.update(counts)
                durations=tuple(DURATION_NAMES.values()) if known_states else ()
                stages=('stage_completions',) if all(r['stage'] in STAGES for r in rows) else ()
                for k in (*durations,*stages,'blockers_resolved'):
                    metrics[k] = float(self.get(k,0))
            elif table == 'runs':
                ended = [r for r in rows if r.get('ended_at') and r.get('started_at')]
                for row in ended:
                    obj = str(row['id'])
                    old,_ = self.previous('run',obj)
                    dur = finite(row['ended_at']-row['started_at'])
                    if not baseline and old and old.get('status') != row['status'] and dur is not None and dur >= 0:
                        self.add('run_seconds',dur)
                    self.keep('run',obj,{'status':row['status']},now,old)
                for row in rows:
                    if not row.get('ended_at'):
                        obj = str(row['id'])
                        self.keep('run',obj,{'status':row['status']},now,self.previous('run',obj)[0])
            elif table == 'trades':
                metrics.update(trades_reported=len(rows),
                               trades_proposed=sum(r['status'] in ('proposed','cart_ready') for r in rows),
                               trades_placed=sum(r['status'] in ('committed','open','settled','closed') for r in rows),
                               trades_completed=sum(r['status'] in ('settled','closed') for r in rows))
                for row in rows:
                    obj = str(row['id']) + ':' + str(row.get('created_at',''))
                    old,_ = self.previous('trade',obj)
                    if not baseline and row['status'] in ('settled','closed') and (not old or old['status'] not in ('settled','closed')):
                        self.emit('execution_completed',obj,now)
                    self.keep('trade',obj,{'status':row['status']},now,old)
            elif table == 'fits':
                self.put('fits_observed',len(rows))
            elif table == 'usage':
                values = [finite(r['cost_usd']) for r in rows]
                if all(v is not None and v >= 0 for v in values):
                    metrics['known_costs_usd'] = sum(values)
        metrics.update(self.vault_metrics(tables,now,available_before))
        metrics.update(self.operating_metrics(tables,cols,now,available_before))
        if self.get('first_observed_at') is None:
            self.put('first_observed_at',now)
        metrics['active_seconds']=float(self.get('active_seconds',0))
        if self.actions_available:
            metrics.update({k:float(self.get(k,0)) for k in ('meaningful_actions','interventions')})
        metrics = {k:v for k,v in metrics.items() if finite(v) is not None}
        snapshot = dict(captured_at=now,metrics=metrics,capabilities=sorted(metrics))
        self.put('snapshot',snapshot)
        self.put('available_tables',sorted(tables))
        self.put('sharing',sharing)
        self.put('observed_at',now)
        self.c.commit()
        return snapshot

    def vault_metrics(self,tables,now,available_before):
        """Count only new member additions; opaque tombstones survive edits and deletion."""
        rows=tables.get('vault_entries')
        if rows is None:
            return {}
        usable='vault_saves' in tables
        baseline=not usable or 'vault_entries' not in available_before or 'vault_saves' not in available_before
        if baseline:
            self.put('vault_baseline_at',now)
        baseline_at=float(self.get('vault_baseline_at',now))
        signals={}
        for event in tables.get('vault_saves',[]):
            self.put('vault_event_cursor',event['id'])
            if event.get('completed_by')=='human' and event.get('kind') in ('login','api_key') \
                    and isinstance(event.get('entry_id'),int) and not isinstance(event.get('entry_id'),bool):
                signals.setdefault(event['entry_id'],[]).append(event)
        for row in rows:
            slot=row.get('slot_id')
            if not isinstance(slot,str) or not re.fullmatch('[0-9a-f]{64}',slot):
                continue
            old,_=self.previous('vault_slot',slot)
            created=finite(row.get('created_at')); updated=finite(row.get('updated_at'))
            matching=created is not None and updated is not None and any(
                event['kind']==row['kind'] and finite(event['ts']) is not None
                and created<=event['ts']<=now+5 and abs(event['ts']-updated)<=90
                for event in signals.get(row['id'],[]))
            if not baseline and old is None and row['kind'] in ('login','api_key') \
                    and created is not None and baseline_at<created<=now and matching:
                kind='vault_login_added' if row['kind']=='login' else 'vault_api_key_added'
                metric='vault_logins_added' if row['kind']=='login' else 'vault_api_keys_added'
                if self.emit(kind,slot,now,'human'):
                    self.add(metric,1)
            if old is None:
                self.remember('vault_slot',slot,{},now)
        if not usable:
            return {}
        return {key:float(self.get(key,0)) for key in ('vault_logins_added','vault_api_keys_added')}

    def operating_metrics(self,tables,cols,now,available_before):
        """Versioned RO predicates from workflow_schema/menus/flags; unknown contract = no signal."""
        required = {'businesses':{'id','market_id','stage','status','started','run_on','meta'},
                    'collectors':{'id','business_id','status','every_minutes','last_at','last_exit','failures'},
                    'schedule_versions':{'id','business_id','doc'},
                    'menus':{'id','business_id','status','trigger','created_at','closed_at','expires_at','fit_id','trade_id'},
                    'fits':{'id','status','engine'},'trades':{'id','status'}}
        if any(not fields <= cols.get(table,set()) for table,fields in required.items()):
            return {}
        if any(state_kind(r,now) is None for r in tables['businesses']):
            return {}
        if any(r['status'] not in ('assembling','ready','fitting','fitted','proposed','executed','no_trade','failed','expired','superseded') for r in tables['menus']):
            return {}
        businesses={str(r['id']):r for r in tables['businesses']}
        fits={str(r['id']):r for r in tables['fits']}
        trades={str(r['id']):r for r in tables['trades']}
        schedules={}
        for r in sorted(tables['schedule_versions'],key=lambda row:row['id']):
            runs=r.get('runs')
            schedules[str(r['business_id'])] = safe_doc(r['doc']) if r.get('doc') is not None or runs is None \
                else {'runs':json.loads(runs)}
        collectors_by_bid={}
        for r in tables['collectors']:
            if r['status']=='active':
                collectors_by_bid.setdefault(str(r['business_id']),[]).append(r)
        human_latest={}
        for t in tables.get('tasks',[]):
            stamp=finite(t.get('updated_at'))
            if actor_of(t.get('answered_by'))=='human' and stamp is not None:
                bid=str(t.get('business_id'))
                human_latest[bid]=max(human_latest.get(bid,0),stamp)
        healthy=set(); families=set()
        for bid,b in businesses.items():
            family=str(b['market_id']); families.add(family)
            since=b.get('operating_since') if b['meta'] is None else safe_doc(b['meta']).get('operating_since')
            operating=b['stage']=='monitor' or (finite(since) or 0)>0
            scheduled=any(isinstance(r,dict) and r.get('enabled',True) is True
                          for r in schedules.get(bid,{}).get('runs',[]))
            collectors=collectors_by_bid.get(bid,[])
            fresh=bool(collectors) and all(r['last_exit']==0 and r['failures']==0
                and finite(r['last_at']) is not None and finite(r['every_minutes']) is not None
                and r['every_minutes']>0 and 0<=now-r['last_at']<=max(90,r['every_minutes']*120+30)
                for r in collectors)
            if b['started']==1 and b['run_on']==1 and b['status']=='running' and operating and scheduled and fresh:
                healthy.add(family)
        seven=0
        for family in families:
            old,at=self.previous('health',family)
            current=family in healthy
            continuous=0
            gap=now-at
            if current and old and old.get('healthy') and 0<=gap<=MAX_GAP_S:
                continuous=old.get('continuous_s',0)+gap
                self.add('healthy_seconds',gap)
            if current and continuous>=7*86400:
                seven+=1
            if current and continuous>=60:
                self.emit('business_healthy','family:'+family,now,family_id=_opaque(family))
            self.remember('health',family,{'healthy':current,'continuous_s':continuous},now)
        out=dict(healthy_businesses=len(healthy),healthy_businesses_seven_days=seven,
                 healthy_business_days=float(self.get('healthy_seconds',0))/86400)
        success=scheduled=on_time=0
        attribution={'business_id','answered_by','updated_at'} <= cols.get('tasks',set())
        for m in tables['menus']:
            obj=str(m['id']); bid=str(m['business_id'])
            old,at=self.previous('cycle',obj)
            closed=finite(m['closed_at']); created=finite(m['created_at']); expires=finite(m['expires_at'])
            fit=fits.get(str(m['fit_id']))
            trade=trades.get(str(m['trade_id']))
            done=m['status'] in ('executed','no_trade') and closed is not None and created is not None and closed>=created \
                and fit is not None and fit['status']=='done' and fit.get('engine') not in ('p34-mock','local')
            if m['status']=='executed':
                done=done and trade is not None and trade['status'] in ('committed','open','settled','closed')
            if done:
                success+=1
            is_scheduled=isinstance(m['trigger'],str) and m['trigger'].startswith('schedule:')
            terminal=m['status'] in ('executed','no_trade','failed','expired') and closed is not None
            if is_scheduled and terminal and expires is not None:
                scheduled+=1
                on_time+=int(bool(done and closed<=expires))
            contiguous=bool(old and old.get('contiguous') and 0<=now-at<=MAX_GAP_S)
            if old is None:
                contiguous='menus' in available_before and not terminal and created is not None and created>=self.get('first_observed_at',now)
            human=False
            if attribution and created is not None:
                human=human_latest.get(bid,0)>=created
                human=human or float(self.get('last_human_action',0))>=created
            autonomous=bool(self.actions_available and contiguous and attribution and not human and not (old or {}).get('human'))
            if done and 'menus' in available_before and (not old or not old.get('done')):
                outcome=dict(outcome='no_trade' if m['status']=='no_trade' else 'executed',business_id=_opaque(bid))
                if self.actions_available and contiguous and attribution:
                    outcome['autonomous']=autonomous
                if is_scheduled and expires is not None:
                    outcome['on_time']=bool(closed<=expires)
                if self.emit('operating_cycle',obj,now,'robot' if autonomous else 'assisted',**outcome):
                    if self.actions_available and contiguous and attribution:
                        self.add('autonomous_eligible_cycles',1)
                        if autonomous:
                            self.add('autonomous_cycles',1)
            self.remember('cycle',obj,{'done':bool(done),'contiguous':contiguous,'human':human or (old or {}).get('human',False)},now)
        out.update(operating_cycles=success,scheduled_cycles=scheduled,on_time_cycles=on_time)
        if scheduled:
            out['on_time_percent']=100*on_time/scheduled
        if self.actions_available and attribution:
            out.update({k:float(self.get(k,0)) for k in ('autonomous_cycles','autonomous_eligible_cycles')})
        return out

    def payload(self):
        return dict(schema_version=SCHEMA_VERSION,install_id=self.install_id,source='builder',
                    snapshot=self.get('snapshot'),events=[json.loads(r[0]) for r in self.c.execute('SELECT data FROM outbox LIMIT 100')])

    def acknowledge(self, events):
        self.c.executemany('DELETE FROM outbox WHERE id=?', ((e['id'],) for e in events))
        self.c.commit()

    def close(self):
        self.reader.close()
        self.c.close()


class Worker:
    """Owns the observer connection."""
    transport = None

    def __init__(self, core_path, state_path, key=None, hub_url=None, install_id=None, actions_available=False):
        self.actions_available=actions_available
        self.paths = (core_path,state_path)
        self.key, self.hub_url, self.install_id = key,hub_url,install_id
        self.queue = queue.Queue(maxsize=256)
        self.stop = threading.Event()
        self.thread = None
        self.status = {'observed_at':None,'available':False}

    def enqueue(self,item):
        try:
            self.queue.put_nowait(item)
            return True
        except queue.Full:
            return False

    def start(self):
        if not self.thread:
            self.thread = threading.Thread(target=self.run,daemon=True,name='engagement-observer')
            self.thread.start()

    def run(self):
        observer = client = None
        lock_file = None
        try:
            lock_path = Path(str(self.paths[1])+'.lock')
            lock_path.parent.mkdir(parents=True,exist_ok=True)
            lock_file = lock_path.open('a')
            fcntl.flock(lock_file,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if lock_file:
                lock_file.close()
            return
        next_poll = next_send = 0
        was_paused=False
        while not self.stop.is_set():
            if not flag('HCB_ENGAGEMENT'):
                was_paused=True
                for _ in range(256):
                    try:
                        self.queue.get_nowait()
                    except queue.Empty:
                        break
                self.status={'observed_at':self.status.get('observed_at'),'available':False,'paused':True}
                if observer:
                    observer.reader.close()
                if client is not None:
                    client.close()
                    client = None
                self.stop.wait(.5)
                continue
            try:
                if observer is None:
                    observer = Observer(*self.paths,install_id=self.install_id,actions_available=self.actions_available)
                if was_paused:
                    observer.put('available_tables',[])
                    observer.c.execute('UPDATE objects SET observed_at=0')
                    observer.c.commit()
                    next_poll=next_send=0
                    was_paused=False
                now = time.time()
                for _ in range(256):
                    try:
                        item = self.queue.get_nowait()
                    except queue.Empty:
                        break
                    if item[0] == 'activity':
                        observer.activity(*item[1:],now=now)
                    elif item[0] == 'action':
                        observer.human_action(*item[1:],now=now)
                if now >= next_poll:
                    snapshot = observer.poll(now)
                    self.status = {'observed_at':now,'available':True,'capabilities':snapshot['capabilities']}
                    next_poll = now + POLL_S
                if now >= next_send and self.hub_url and self.key and observer.get('sharing',False):
                    if client is None:
                        import http.cookiejar
                        import httpx
                        jar=http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
                        client = httpx.Client(timeout=httpx.Timeout(3,connect=1),cookies=jar,transport=self.transport)
                    payload = observer.payload()
                    response = client.post(self.hub_url+'/v1/achievements/ingest',json=payload,
                                           headers={'Authorization':'Bearer '+self.key,'X-HCB-Install':observer.install_id})
                    if response.status_code == 200 and response.json().get('ok') is True:
                        acknowledgement=response.json()
                        ids=acknowledgement.get('acknowledged_event_ids')
                        if isinstance(ids,list):
                            observer.acknowledge([event for event in payload['events'] if event['id'] in ids])
                        delay=finite(acknowledgement.get('next_after_seconds'))
                        next_send = now + max(15,min(delay or 60,86400))
                        pending = observer.c.execute('SELECT id,data FROM activity_outbox LIMIT 20').fetchall()
                        for window_id,raw in pending:
                            activity = json.loads(raw)
                            if activity['ended_at'] < now-86400:
                                observer.c.execute('DELETE FROM activity_outbox WHERE id=?',(window_id,))
                                continue
                            answer = client.post(self.hub_url+'/v1/achievements/activity',json=activity,
                                headers={'Authorization':'Bearer '+self.key})
                            if answer.status_code == 200 and answer.json().get('ok') is True:
                                observer.c.execute('DELETE FROM activity_outbox WHERE id=?',(window_id,))
                            else:
                                break
                        observer.c.commit()
                    else:
                        next_send = now + (3600 if response.status_code in (401,403,404) else 60)
            except Exception:
                if observer:
                    observer.c.rollback()
                self.status = {'observed_at':self.status.get('observed_at'),'available':False}
                next_poll, next_send = time.time()+POLL_S,time.time()+60
            self.stop.wait(.5)
        if observer:
            observer.close()
        if client is not None:
            client.close()
        lock_file.close()

    def close(self):
        self.stop.set()


_worker = None


def _new_worker(*,actions_available=False):
    from . import config
    install_id = None
    try:
        candidate = config.INSTALL_ID_FILE.read_text().strip()
        if re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}',candidate):
            install_id = candidate
    except OSError:
        pass
    key = config.read_secret_file(config.P34_KEY_FILE) if config.EDITION == 'cloud' else None
    return Worker(config.DB_PATH,Path(os.environ.get('HCB_ENGAGEMENT_DB',str(config.HOME/'engagement.sqlite'))),
                  key=key,hub_url=config.HUB_URL,install_id=install_id,actions_available=actions_available)


def install(app):
    """Optional entry point."""
    global _worker
    from fastapi import APIRouter, HTTPException, Request
    from starlette.concurrency import run_in_threadpool
    from . import app_access, caller, hub_store
    if env_on('HCB_ENGAGEMENT') and _worker is None:
        _worker = _new_worker(actions_available=True)
        _worker.start()
    router = APIRouter()
    owner = {'seen': (0.0, None)}

    def member(request):
        if caller.of(request)['agent']:
            raise HTTPException(403,'Achievements are private to the member.')
        viewer = app_access.header_viewer(request)
        if viewer:
            try:
                at, account_id = owner['seen']
                if account_id is None or not 0 <= time.monotonic()-at < OWNER_TTL_S:
                    account = hub_store.json_of(hub_store.call('GET','/v1/account',timeout=2))
                    account_id = int(account.get('account_id',-1))
                    if account_id >= 0:
                        owner['seen'] = (time.monotonic(), account_id)
                if account_id != viewer['id']:
                    raise HTTPException(403,'Achievements are private to the owner.')
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(403,'The owner identity is unavailable.') from None

    def proxy(method,path,body=None,params=None):
        available = env_on('HCB_ACHIEVEMENTS') if path == 'preferences' else flag('HCB_ACHIEVEMENTS')
        if not available:
            return {'enabled':False,'unavailable':True}
        try:
            response = hub_store.call(method,'/v1/achievements/'+path,json=body,params=params,timeout=3)
            if len(response.content) > 2_000_000:
                return {'enabled':False,'unavailable':True}
            data = hub_store.json_of(response)
            return data if isinstance(data,dict) else {'enabled':False,'unavailable':True}
        except Exception:
            return {'enabled':False,'unavailable':True}

    async def json_body(request):
        raw=bytearray()
        try:
            length=request.headers.get('content-length')
            if length is not None and (not length.isdigit() or int(length)>32_768):
                raise HTTPException(413,'Achievement request is too large.')
            async for chunk in request.stream():
                if len(raw)+len(chunk)>32_768:
                    raise HTTPException(413,'Achievement request is too large.')
                raw.extend(chunk)
            data=json.loads(raw) if raw else {}
        except (ValueError,UnicodeError):
            raise HTTPException(422,'Invalid achievement JSON.') from None
        if not isinstance(data,dict):
            raise HTTPException(422,'Achievement JSON must be an object.')
        return data

    @router.get('/api/achievements/bootstrap')
    def bootstrap(request: Request):
        member(request)
        data = proxy('GET','bootstrap')
        if data.get('enabled'):
            prefix = request.scope.get('root_path','').rstrip('/')
            data.update(surface='builder',api_base=prefix+'/api/achievements',
                        asset_base='/hub/web/achievements',gallery_url='/hub/achievements',page_url='/hub/achievements')
        return data

    @router.get('/api/achievements/{section}')
    def read(section: str,request: Request):
        member(request)
        if section not in ('summary','overview','gallery','catalog','ladders','status','events','preferences'):
            raise HTTPException(404)
        if section == 'status':
            return {'enabled':flag('HCB_ENGAGEMENT'),**((_worker.status if _worker else {'available':False}))}
        params = None
        if section == 'events':
            try:
                after = int(request.query_params.get('after',0))
                limit = int(request.query_params.get('limit',100))
            except ValueError:
                raise HTTPException(422,'Invalid event cursor.') from None
            if after < 0 or not 1 <= limit <= 100:
                raise HTTPException(422,'Invalid event cursor.')
            params = {'after':after,'limit':limit}
        return proxy('GET',section,params=params)

    @router.post('/api/achievements/activity')
    async def activity(request: Request):
        await run_in_threadpool(member,request)
        if not _worker or not flag('HCB_ENGAGEMENT'):
            return {'enabled':False,'unavailable':True}
        body=await json_body(request)
        sid, seq, elapsed = body.get('session_id'),body.get('sequence'),body.get('elapsed_seconds')
        if 'window_id' in body:
            sid,seq = body.get('window_id'),0
            elapsed = body.get('active_seconds')
            def stamp(value):
                if isinstance(value,str):
                    try:
                        return datetime.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()
                    except (ValueError,OverflowError):
                        return None
                return finite(value)
            start,end = stamp(body.get('started_at')),stamp(body.get('ended_at'))
            if start is None or end is None or not 0 < end-start <= 60 or abs(time.time()-end)>300 \
                    or finite(elapsed) is None or not 0 <= elapsed <= end-start:
                raise HTTPException(422,'Invalid coarse activity interval.')
        if not isinstance(sid,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}',sid) \
                or isinstance(seq,bool) or not isinstance(seq,int) or not 0 <= seq <= 1e9 \
                or finite(elapsed) is None or not 0 <= elapsed <= 60:
            raise HTTPException(422,'Invalid coarse activity interval.')
        return {'ok':_worker.enqueue(('activity',_opaque(sid),seq,float(elapsed)))}

    @router.patch('/api/achievements/preferences')
    async def patch_preferences(request: Request):
        await run_in_threadpool(member,request)
        body=await json_body(request)
        return await run_in_threadpool(proxy,'PATCH','preferences',body)

    @router.post('/api/achievements/{section}')
    async def write(section: str,request: Request):
        await run_in_threadpool(member,request)
        if section not in ('preferences','ack'):
            raise HTTPException(404)
        body=await json_body(request)
        return await run_in_threadpool(proxy,'POST',section,body)

    app.include_router(router)

    @app.middleware('http')
    async def observe_action(request: Request,call_next):
        response = await call_next(request)
        try:
            if _worker and flag('HCB_ENGAGEMENT') and 200 <= response.status_code < 300 \
                    and request.method in ('POST','PUT','PATCH','DELETE') \
                    and request.headers.get('x-hcb-ui') == '1' and not caller.of(request)['agent']:
                route = getattr(request.scope.get('route'),'path','')
                if route.startswith('/api/') and not route.startswith(('/api/achievements','/api/agent/','/api/vault','/api/login')):
                    viewer = app_access.header_viewer(request)
                    owner = app_access._owner.get('value') or app_access._owner.get('good')
                    if not viewer or (owner and viewer['id'] == owner['id']):
                        meaningful=route in ('/api/businesses','/api/byom','/api/compile_existing') or route.startswith(('/api/tasks/','/api/businesses/','/api/trades/','/api/portfolios/','/api/collectors/'))
                        if meaningful and '/browser/' not in route:
                            _worker.enqueue(('action',request.path_params.get('tid')))
        except Exception:
            pass
        return response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observe',action='store_true',help='run the standalone read-only observer')
    args = parser.parse_args()
    if not args.observe:
        parser.error('--observe is required')
    os.environ.setdefault('HCB_ENGAGEMENT','1')
    worker = _new_worker()
    worker.start()
    try:
        while worker.thread.is_alive():
            worker.thread.join(1)
    except KeyboardInterrupt:
        worker.close()


if __name__ == '__main__':
    main()
