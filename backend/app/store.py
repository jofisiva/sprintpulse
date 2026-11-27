import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from . import config


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Store:
    def __init__(self, path=None):
        self.path = path or config.DB
        with self.connection() as db:
            db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, synthetic INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, sprint_id TEXT NOT NULL,
                snapshot_at TEXT NOT NULL, hash TEXT NOT NULL, tasks TEXT NOT NULL, UNIQUE(project_id,sprint_id,snapshot_at));
            CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
                title TEXT NOT NULL, content TEXT NOT NULL, occurred_at TEXT NOT NULL, task_ids TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sync(source_id TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                kind TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL,
                hash TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(run_id,revision));
            CREATE TABLE IF NOT EXISTS approvals(key TEXT PRIMARY KEY, run_id TEXT NOT NULL, revision INTEGER NOT NULL,
                decision TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
            ''')
            if 'parent_run_id' not in {r[1] for r in db.execute('PRAGMA table_info(runs)')}:
                db.execute('ALTER TABLE runs ADD COLUMN parent_run_id TEXT')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def query(self, sql, args=(), one=False):
        with self.connection() as db:
            rows = [dict(r) for r in db.execute(sql, args).fetchall()]
        return (rows[0] if rows else None) if one else rows

    def execute(self, sql, args=()):
        with self.connection() as db:
            db.execute(sql, args)

    def snapshot(self, project, snapshot_id=None):
        sql = 'SELECT * FROM snapshots WHERE project_id=?'
        args = [project]
        if snapshot_id:
            sql += ' AND id=?'
            args.append(snapshot_id)
        row = self.query(sql + ' ORDER BY snapshot_at DESC LIMIT 1', args, one=True)
        if not row:
            raise ValueError('No snapshot found for this project. Load sample data or import a CSV.')
        row['tasks'] = json.loads(row['tasks'])
        return row

    def import_snapshot(self, project, sprint, at, tasks):
        tasks = sorted(tasks, key=lambda t: t['task_id'])
        hashed = digest(tasks)
        with self.connection() as db:
            old = db.execute('SELECT id,hash FROM snapshots WHERE project_id=? AND sprint_id=? AND snapshot_at=?',
                             (project, sprint, at)).fetchone()
            if old:
                if old['hash'] != hashed:
                    raise ValueError('Conflicting content for this sprint and timestamp. Use a new snapshot timestamp.')
                return old['id']
            sid = uuid.uuid4().hex
            db.execute('INSERT INTO snapshots VALUES(?,?,?,?,?,?)', (sid, project, sprint, at, hashed, json.dumps(tasks)))
            for task in tasks:
                source_id = f'{sid}:{task["task_id"]}'
                db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?)', (source_id, project, 'task', task['title'],
                    json.dumps(task), at, json.dumps([task['task_id']])))
        return sid

    def source(self, project, source_id):
        return self.query('SELECT * FROM sources WHERE project_id=? AND id=?', (project, source_id), one=True)

    def event(self, run_id, kind, **payload):
        self.execute('INSERT INTO events(run_id,kind,payload,created_at) VALUES(?,?,?,?)',
                     (run_id, kind, json.dumps(payload), now()))

    def run(self, run_id):
        row = self.query('SELECT * FROM runs WHERE id=?', (run_id,), one=True)
        if row:
            row['result'] = json.loads(row['result']) if row['result'] else None
            row['reports'] = self.query('SELECT * FROM reports WHERE run_id=? ORDER BY revision DESC', (run_id,))
            for report in row['reports']:
                report['evidence'] = json.loads(report['evidence'])
        return row
