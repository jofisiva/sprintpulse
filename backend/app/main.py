import asyncio
import csv
import io
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, PlainTextResponse
from pydantic import BaseModel, Field
from langgraph.types import Command
from . import config
from .store import Store, now, digest
from .domain import analyze, validate_csv
from .memory import MemoryService
from .checkpoints import SQLiteCheckpointer
from .agents import AgentEngine

store=Store()
memory=MemoryService(store)
checkpoint=SQLiteCheckpointer(config.DATA/'checkpoints.sqlite3')
engine=AgentEngine(store,memory,checkpoint)
pool=ThreadPoolExecutor(max_workers=1)
sync_pool=ThreadPoolExecutor(max_workers=1)
review_lock=threading.RLock()
sync_projects=set()
sync_lock=threading.Lock()


def process_run(run_id, resume=None):
    run=store.run(run_id)
    if not run:return
    cfg={'configurable':{'thread_id':run_id},'recursion_limit':30}
    store.execute('UPDATE runs SET status=?,error=NULL WHERE id=?',('running',run_id))
    store.event(run_id,'run_started')
    try:
        state=engine.graph.get_state(cfg)
        if resume is not None:
            command=Command(resume=resume)
        elif state.values:
            if state.tasks and any(t.interrupts for t in state.tasks):
                # Recover a submitted review if the process died before resume.
                approvals=store.query('SELECT payload FROM approvals WHERE run_id=? AND revision=? ORDER BY created_at DESC LIMIT 1',
                                      (run_id,state.values.get('revision',1)),one=True)
                if approvals:command=Command(resume=json.loads(approvals['payload']))
                else:
                    store.execute('UPDATE runs SET status=? WHERE id=?',('review',run_id));return
            else:command=None
        else:
            command={'run_id':run_id,'project_id':run['project_id'],'snapshot_id':run['snapshot_id'],
                     'kind':run['kind'],'question':run['question']}
            if run.get('parent_run_id'):
                previous=store.run(run['parent_run_id'])
                if previous and previous['project_id']==run['project_id'] and previous['snapshot_id']==run['snapshot_id'] and previous['result']:
                    command['prior_context']={'question':previous['question'],'answer':previous['result']['body'][:8000]}
        result=engine.graph.invoke(command,cfg)
        state=engine.graph.get_state(cfg)
        paused=bool(state.tasks and any(t.interrupts for t in state.tasks))
        status='review' if paused else 'completed'
        output={'body':state.values.get('body',''),'evidence_ids':state.values.get('evidence',[]),
                'warnings':state.values.get('warnings',[]),'facts':state.values.get('facts',{}),
                'tool_calls':state.values.get('tool_calls',0),'model_calls':state.values.get('model_calls',0)}
        store.execute('UPDATE runs SET status=?,result=? WHERE id=?',(status,json.dumps(output),run_id))
        store.event(run_id,'review_required' if paused else 'run_completed')
    except Exception as error:
        # Provider exceptions may include request details. Never persist their text.
        safe=str(error) if isinstance(error,ValueError) else 'Provider or workflow error. Check connectivity, configuration, and account limits; then retry.'
        store.execute('UPDATE runs SET status=?,error=? WHERE id=?',('failed',safe[:300],run_id))
        store.event(run_id,'run_failed',message=safe[:300])


@asynccontextmanager
async def lifespan(app):
    for row in store.query("SELECT id FROM runs WHERE status IN ('queued','running')"):
        pool.submit(process_run,row['id'])
    yield
    sync_pool.shutdown(wait=True)
    pool.shutdown(wait=True)
    checkpoint.close()


app=FastAPI(title='SprintPulse API',version='0.1.0',lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=[config.ORIGIN,'http://127.0.0.1:3000'],allow_methods=['GET','POST'],allow_headers=['Content-Type','Last-Event-ID'])


def project_exists(project):
    row=store.query('SELECT * FROM projects WHERE id=?',(project,),one=True)
    if not row:raise HTTPException(404,'Project not found')
    return row


def get_run(run_id):
    run=store.run(run_id)
    if not run:raise HTTPException(404,'Run not found')
    return run


@app.get('/api/v1/health')
def health():
    return {'status':'ready','nebius_configured':bool(config.NEBIUS_KEY and config.MODEL),'mem0_configured':bool(config.MEM0_KEY),'mode':'local single user'}


@app.get('/api/v1/projects')
def projects():return store.query('SELECT * FROM projects ORDER BY name')


class ProjectInput(BaseModel):
    name:str=Field(min_length=1,max_length=100)


@app.post('/api/v1/projects')
def create_project(body:ProjectInput):
    pid=uuid.uuid4().hex
    store.execute('INSERT INTO projects VALUES(?,?,?)',(pid,body.name,0))
    return {'id':pid,'name':body.name,'synthetic':False}


@app.post('/api/v1/projects/sample')
def sample():
    data=json.loads((config.BASE.parent/'data/sample/project.json').read_text())
    pid=data['id']
    store.execute('INSERT OR IGNORE INTO projects VALUES(?,?,?)',(pid,data['name'],1))
    for snapshot in data['snapshots']:
        store.import_snapshot(pid,snapshot['sprint_id'],snapshot['snapshot_at'],snapshot['tasks'])
    for source in data['sources']:
        store.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?,?)',
          (source['id'],pid,source['kind'],source['title'],source['content'],source['occurred_at'],json.dumps(source['task_ids'])))
    return {'id':pid,'name':data['name'],'synthetic':True}


@app.get('/api/v1/projects/{project}/snapshots')
def snapshots(project:str):
    project_exists(project)
    return store.query('SELECT id,sprint_id,snapshot_at FROM snapshots WHERE project_id=? ORDER BY snapshot_at DESC',(project,))


@app.get('/api/v1/projects/{project}/overview')
def overview(project:str,snapshot_id:str|None=None):
    project_exists(project)
    try:return analyze(store,project,snapshot_id)
    except ValueError as e:raise HTTPException(404,str(e))


@app.get('/api/v1/projects/{project}/sources/{source_id}')
def source(project:str,source_id:str):
    result=store.source(project,source_id)
    if not result:raise HTTPException(404,'Source not found')
    return result


@app.get('/api/v1/template')
def template():
    return PlainTextResponse((config.BASE.parent/'data/sample/tasks-template.csv').read_text(),media_type='text/csv',
        headers={'Content-Disposition':'attachment; filename="sprintpulse-tasks.csv"'})


@app.post('/api/v1/projects/{project}/imports/preview')
async def preview(project:str,file:UploadFile=File(...)):
    project_exists(project)
    content=await file.read(5*1024*1024+1)
    try:payload=validate_csv(content)
    except (ValueError,UnicodeError) as e:raise HTTPException(422,str(e))
    preview_id=uuid.uuid4().hex
    store.execute('INSERT INTO previews VALUES(?,?,?)',(preview_id,project,json.dumps(payload)))
    return {'preview_id':preview_id,'task_count':len(payload['tasks']),'sprint_id':payload['sprint_id'],'snapshot_at':payload['snapshot_at'],'tasks':payload['tasks'][:5]}


@app.post('/api/v1/projects/{project}/imports/{preview_id}/commit')
def commit(project:str,preview_id:str):
    row=store.query('SELECT * FROM previews WHERE id=? AND project_id=?',(preview_id,project),one=True)
    if not row:raise HTTPException(404,'Preview not found')
    data=json.loads(row['payload'])
    try:sid=store.import_snapshot(project,data['sprint_id'],data['snapshot_at'],data['tasks'])
    except ValueError as e:raise HTTPException(409,str(e))
    return {'snapshot_id':sid}


@app.get('/api/v1/projects/{project}/memory')
def memory_status(project:str):
    project_exists(project)
    return memory.status(project)


@app.post('/api/v1/projects/{project}/memory-sync')
def memory_sync(project:str):
    project_exists(project)
    with sync_lock:
        if project in sync_projects:return {'status':'running'}
        sync_projects.add(project)
    def job():
        try:memory.sync(project)
        finally:
            with sync_lock:sync_projects.discard(project)
    sync_pool.submit(job)
    return {'status':'queued'}


class RunInput(BaseModel):
    kind:Literal['qa','report']='qa'
    question:str=Field(min_length=1,max_length=4000)
    snapshot_id:str
    previous_run_id:str|None=None


@app.post('/api/v1/projects/{project}/runs')
def start_run(project:str,body:RunInput):
    project_exists(project)
    try:store.snapshot(project,body.snapshot_id)
    except ValueError:raise HTTPException(404,'Snapshot not found')
    if body.previous_run_id:
        previous=get_run(body.previous_run_id)
        if previous['project_id']!=project or previous['snapshot_id']!=body.snapshot_id or previous['status']!='completed':
            raise HTTPException(409,'Follow-up context must belong to the same project and snapshot. Start a new question.')
    rid=uuid.uuid4().hex
    store.execute('INSERT INTO runs(id,project_id,snapshot_id,kind,question,status,result,error,created_at,parent_run_id) VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,project,body.snapshot_id,body.kind,body.question,'queued',None,None,now(),body.previous_run_id))
    pool.submit(process_run,rid)
    return {'id':rid,'status':'queued'}


@app.get('/api/v1/runs/{run_id}')
def run_status(run_id:str):return get_run(run_id)


@app.get('/api/v1/runs/{run_id}/events')
async def events(run_id:str,request:Request):
    get_run(run_id)
    try:last=int(request.headers.get('last-event-id','0'))
    except ValueError:last=0
    async def stream():
        cursor=last
        while not await request.is_disconnected():
            rows=store.query('SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq',(run_id,cursor))
            for row in rows:
                cursor=row['seq']
                yield f'id: {cursor}\ndata: {json.dumps({**row,"payload":json.loads(row["payload"])})}\n\n'
            run=store.run(run_id)
            if run['status'] in {'completed','failed','review'}:break
            yield ': heartbeat\n\n'
            await asyncio.sleep(0.5)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-cache'})


@app.get('/api/v1/runs/{run_id}/activity')
def activity(run_id:str):
    get_run(run_id)
    return [{**r,'payload':json.loads(r['payload'])} for r in store.query('SELECT * FROM events WHERE run_id=? ORDER BY seq',(run_id,))]


class ReviewInput(BaseModel):
    revision:int=Field(ge=1)
    hash:str
    decision:Literal['approve','reject','revise']
    idempotency_key:str=Field(min_length=8,max_length=100)
    body:str|None=Field(default=None,max_length=30000)
    feedback:str=Field(default='',max_length=2000)


@app.post('/api/v1/runs/{run_id}/review')
def review(run_id:str,body:ReviewInput):
    with review_lock:
        run=get_run(run_id)
        old=store.query('SELECT * FROM approvals WHERE key=?',(body.idempotency_key,),one=True)
        payload=body.model_dump()
        if old:
            if old['run_id']!=run_id or json.loads(old['payload'])!=payload:raise HTTPException(409,'Idempotency key already used for another request')
            return {'status':'accepted'}
        report=run['reports'][0] if run['reports'] else None
        if run['status']!='review' or not report or report['revision']!=body.revision or report['hash']!=body.hash:
            raise HTTPException(409,'This draft changed or is no longer awaiting review. Refresh before reviewing.')
        if body.decision=='revise' and not body.feedback.strip():raise HTTPException(422,'Explain the requested revision.')
        with store.connection() as db:
            db.execute('INSERT INTO approvals VALUES(?,?,?,?,?,?)',(body.idempotency_key,run_id,body.revision,body.decision,json.dumps(payload),now()))
            db.execute('UPDATE runs SET status=? WHERE id=?',('queued',run_id))
        pool.submit(process_run,run_id,payload)
    return {'status':'accepted'}


@app.get('/api/v1/projects/{project}/reports')
def reports(project:str):
    project_exists(project)
    return store.query("SELECT r.id,r.question,r.status,r.created_at FROM runs r WHERE r.project_id=? AND r.kind='report' ORDER BY r.created_at DESC",(project,))


@app.get('/api/v1/reports/{run_id}/export')
def export(run_id:str):
    run=get_run(run_id)
    if not run['reports'] or run['reports'][0]['status']!='approved':raise HTTPException(409,'Approve this report before exporting.')
    body=run['reports'][0]['body']
    if project_exists(run['project_id'])['synthetic']:body+='\n\nDataset: synthetic learning-platform project.\n'
    return PlainTextResponse(body,media_type='text/markdown',headers={'Content-Disposition':'attachment; filename="sprintpulse-report.md"'})
