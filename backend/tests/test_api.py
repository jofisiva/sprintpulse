import json
from fastapi.testclient import TestClient
from app.store import Store
from app.checkpoints import SQLiteCheckpointer
from app.agents import AgentEngine
from app.memory import MemoryService
from app import main
from test_core import FakeModel,NoMemory


class InlinePool:
    def submit(self,fn,*args):fn(*args)


def test_full_api_report_approval_and_import(tmp_path,monkeypatch):
    store=Store(tmp_path/'domain.db');cp=SQLiteCheckpointer(tmp_path/'checkpoints.db')
    monkeypatch.setattr(main,'store',store)
    monkeypatch.setattr(main,'pool',InlinePool())
    monkeypatch.setattr(main,'memory',MemoryService(store))
    client=TestClient(main.app)
    assert client.get('/api/v1/health').status_code==200
    project=client.post('/api/v1/projects/sample').json()['id']
    assert client.post('/api/v1/projects/sample').status_code==200
    snaps=client.get(f'/api/v1/projects/{project}/snapshots').json()
    assert len(snaps)==3
    sid=snaps[0]['id']
    monkeypatch.setattr(main,'engine',AgentEngine(store,NoMemory(),cp,FakeModel(sid+':SP-001')))
    result=client.post(f'/api/v1/projects/{project}/runs',json={'kind':'report','snapshot_id':sid,'question':'Write report'})
    assert result.status_code==200,result.text
    rid=result.json()['id'];run=client.get('/api/v1/runs/'+rid).json()
    assert run['status']=='review',run
    assert client.get('/api/v1/reports/'+rid+'/export').status_code==409
    report=run['reports'][0]
    review={'revision':report['revision'],'hash':report['hash'],'decision':'approve','idempotency_key':'test-approval-1'}
    wrong={**review,'hash':'stale'}
    assert client.post('/api/v1/runs/'+rid+'/review',json=wrong).status_code==409
    assert client.post('/api/v1/runs/'+rid+'/review',json=review).status_code==200
    assert client.post('/api/v1/runs/'+rid+'/review',json=review).status_code==200
    assert len(store.query('SELECT * FROM approvals'))==1
    exported=client.get('/api/v1/reports/'+rid+'/export')
    assert exported.status_code==200 and 'synthetic' in exported.text
    events=client.get('/api/v1/runs/'+rid+'/activity').json()
    assert any(e['kind']=='agent_started' for e in events)
    assert 'data:' in client.get('/api/v1/runs/'+rid+'/events').text
    new=client.post('/api/v1/projects',json={'name':'Imported project'}).json()['id']
    content=client.get('/api/v1/template').text
    preview=client.post(f'/api/v1/projects/{new}/imports/preview',files={'file':('tasks.csv',content,'text/csv')})
    assert preview.status_code==200,preview.text
    preview_id=preview.json()['preview_id']
    imported=client.post(f'/api/v1/projects/{new}/imports/{preview_id}/commit')
    assert imported.status_code==200
    duplicate=client.post(f'/api/v1/projects/{new}/imports/{preview_id}/commit')
    assert duplicate.json()['snapshot_id']==imported.json()['snapshot_id']
    assert client.get(f'/api/v1/projects/{new}/sources/{sid}:SP-001').status_code==404
    cp.close()
