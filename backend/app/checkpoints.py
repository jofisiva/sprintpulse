"""Small synchronous SQLite LangGraph checkpointer for the local single-worker app.

Stores LangGraph's typed serialization, not Python pickle. Full checkpoints simplify
local operation; each write is transactional. Not intended for distributed workers.
"""
import sqlite3
import threading
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, WRITES_IDX_MAP


class SQLiteCheckpointer(BaseCheckpointSaver):
    def __init__(self, path):
        super().__init__()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
        self.db.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS checkpoints(thread TEXT, ns TEXT, id TEXT, parent TEXT,
          type TEXT, body BLOB, meta_type TEXT, meta BLOB, PRIMARY KEY(thread,ns,id));
        CREATE TABLE IF NOT EXISTS writes(thread TEXT, ns TEXT, checkpoint TEXT, task TEXT, idx INTEGER,
          channel TEXT, type TEXT, body BLOB, PRIMARY KEY(thread,ns,checkpoint,task,idx));''')
        self.db.commit()

    def put(self, config, checkpoint, metadata, new_versions):
        c = config['configurable']; thread, ns = c['thread_id'], c.get('checkpoint_ns','')
        kind, body = self.serde.dumps_typed(checkpoint)
        mt, mb = self.serde.dumps_typed(metadata)
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?,?,?,?,?,?,?)',
                (thread,ns,checkpoint['id'],c.get('checkpoint_id'),kind,body,mt,mb))
        return {'configurable':{'thread_id':thread,'checkpoint_ns':ns,'checkpoint_id':checkpoint['id']}}

    def get_tuple(self, config):
        c=config['configurable'];thread,ns=c['thread_id'],c.get('checkpoint_ns','')
        args=[thread,ns]; sql='SELECT * FROM checkpoints WHERE thread=? AND ns=?'
        if c.get('checkpoint_id'): sql+=' AND id=?';args.append(c['checkpoint_id'])
        with self.lock:
            row=self.db.execute(sql+' ORDER BY id DESC LIMIT 1',args).fetchone()
            if not row:return None
            writes=self.db.execute('SELECT task,channel,type,body FROM writes WHERE thread=? AND ns=? AND checkpoint=? ORDER BY task,idx', (thread,ns,row[2])).fetchall()
        cfg={'configurable':{'thread_id':thread,'checkpoint_ns':ns,'checkpoint_id':row[2]}}
        parent={'configurable':{**cfg['configurable'],'checkpoint_id':row[3]}} if row[3] else None
        return CheckpointTuple(config=cfg,checkpoint=self.serde.loads_typed((row[4],row[5])),
            metadata=self.serde.loads_typed((row[6],row[7])),parent_config=parent,
            pending_writes=[(t,ch,self.serde.loads_typed((ty,b))) for t,ch,ty,b in writes])

    def put_writes(self, config, writes, task_id, task_path=''):
        c=config['configurable']
        with self.lock,self.db:
            for idx,(channel,value) in enumerate(writes):
                index=WRITES_IDX_MAP.get(channel,idx);kind,body=self.serde.dumps_typed(value)
                action='REPLACE' if index<0 else 'IGNORE'
                self.db.execute(f'INSERT OR {action} INTO writes VALUES(?,?,?,?,?,?,?,?)',
                    (c['thread_id'],c.get('checkpoint_ns',''),c['checkpoint_id'],task_id,index,channel,kind,body))

    def list(self, config, *, filter=None, before=None, limit=None):
        with self.lock:
            rows=self.db.execute('SELECT thread,ns,id FROM checkpoints ORDER BY id DESC').fetchall()
        count=0
        for thread,ns,cid in rows:
            c=(config or {}).get('configurable',{})
            if c.get('thread_id') and thread!=c['thread_id']:continue
            if 'checkpoint_ns' in c and ns!=c['checkpoint_ns']:continue
            if before and cid>=before['configurable']['checkpoint_id']:continue
            item=self.get_tuple({'configurable':{'thread_id':thread,'checkpoint_ns':ns,'checkpoint_id':cid}})
            if filter and any(item.metadata.get(k)!=v for k,v in filter.items()):continue
            if limit is not None and count>=limit:return
            count+=1;yield item

    def close(self):
        self.db.close()
