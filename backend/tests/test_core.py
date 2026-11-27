import json
import copy
from pathlib import Path
import pytest
from langgraph.types import Command
from langchain_core.messages import AIMessage
from app.store import Store
from app.domain import analyze,validate_csv,dependencies
from app.checkpoints import SQLiteCheckpointer
from app.agents import AgentEngine

DATA=Path(__file__).resolve().parents[2]/'data/sample/project.json'

@pytest.fixture
def seeded(tmp_path):
    store=Store(tmp_path/'domain.db')
    data=json.loads(DATA.read_text())
    store.execute('INSERT INTO projects VALUES(?,?,?)',(data['id'],data['name'],1))
    ids=[]
    for snap in data['snapshots']:ids.append(store.import_snapshot(data['id'],snap['sprint_id'],snap['snapshot_at'],snap['tasks']))
    return store,data,ids


def test_idempotent_import_and_distinct_sprints(seeded):
    store,data,ids=seeded;s=data['snapshots'][-1]
    for _ in range(10):assert store.import_snapshot(data['id'],s['sprint_id'],s['snapshot_at'],s['tasks'])==ids[-1]
    result=analyze(store,data['id'])
    assert result['snapshot_count']==3
    assert result['blocked']==3
    assert result['persistent_blockers']==2
    assert not any(f['task_id']=='SP-005' for f in result['findings'])
    assert len(store.query('SELECT * FROM snapshots'))==3


def test_import_conflict_is_atomic(seeded):
    store,data,ids=seeded;s=copy.deepcopy(data['snapshots'][-1]);s['tasks'][0]['status']='done'
    with pytest.raises(ValueError,match='Conflicting'):store.import_snapshot(data['id'],s['sprint_id'],s['snapshot_at'],s['tasks'])
    assert store.snapshot(data['id'])['tasks'][0]['status']=='blocked'


def test_scope_and_future_history(seeded):
    store,data,ids=seeded
    with pytest.raises(ValueError):store.snapshot('different-project',ids[0])
    old=analyze(store,data['id'],ids[0])
    assert old['persistent_blockers']==0
    assert old['snapshot_count']==1
    assert store.source('different-project',ids[0]+':SP-001') is None


def test_csv_validation():
    content=(DATA.parent/'tasks-template.csv').read_bytes()
    assert len(validate_csv(content)['tasks'])==25
    with pytest.raises(ValueError):validate_csv(content.replace(b'blocked',b'invalid',1))
    with pytest.raises(ValueError):validate_csv(content.replace(b'2026-11-01T10:00:00+00:00',b'2026-12-01T10:00:00+00:00',1))


def test_dependency_cycle_terminates(seeded):
    store,data,ids=seeded
    task=data['snapshots'][-1]['tasks'];task[0]['dependency_ids']=['SP-002']
    sid=store.import_snapshot(data['id'],'Sprint 4','2026-11-24T18:00:00+00:00',task)
    assert any(x.get('cycle') for x in dependencies(store,data['id'],sid,'SP-001'))


class FakeModel:
    def __init__(self,source_id):self.source_id=source_id
    def bind_tools(self,tools):return self
    def invoke(self,messages):
        return AIMessage(content=json.dumps({'claims':[{'text':'Payment integration is blocked.','evidence_ids':[self.source_id],
            'task_id':'SP-001','observed_status':'blocked'}],'context_requests':[],'uncertainties':[]}))


class NoMemory:
    def search(self,*args):raise RuntimeError('not used')


def test_durable_human_review_and_restart(seeded,tmp_path):
    store,data,ids=seeded;path=tmp_path/'checkpoints.db';cp=SQLiteCheckpointer(path)
    engine=AgentEngine(store,NoMemory(),cp,FakeModel(ids[-1]+':SP-001'))
    cfg={'configurable':{'thread_id':'test-run'}}
    state={'run_id':'test-run','project_id':data['id'],'snapshot_id':ids[-1],'kind':'report','question':'Write report'}
    result=engine.graph.invoke(state,cfg)
    assert '__interrupt__' in result
    assert store.query('SELECT status FROM reports',one=True)['status']=='draft'
    cp.close()
    cp=SQLiteCheckpointer(path);engine=AgentEngine(store,NoMemory(),cp,FakeModel(ids[-1]+':SP-001'))
    engine.graph.invoke(Command(resume={'decision':'approve'}),cfg)
    assert store.query('SELECT status FROM reports',one=True)['status']=='approved'
    assert len(store.query('SELECT * FROM reports'))==1
    cp.close()


def test_simple_question_skips_other_agents(seeded,tmp_path):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'c.db')
    engine=AgentEngine(store,NoMemory(),cp,FakeModel(ids[-1]+':SP-001'))
    result=engine.graph.invoke({'run_id':'qa','project_id':data['id'],'snapshot_id':ids[-1],'kind':'qa','question':'Status?'},{'configurable':{'thread_id':'qa'}})
    assert result['model_calls']==1
    agents=[json.loads(r['payload']).get('agent') for r in store.query("SELECT payload FROM events WHERE kind='agent_started'")]
    assert agents==['analyst']
    cp.close()


def test_evidence_validation_rejects_fabrication(seeded,tmp_path):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'c.db')
    engine=AgentEngine(store,NoMemory(),cp,FakeModel('invented-source'))
    with pytest.raises(ValueError,match='evidence validation'):
        engine.graph.invoke({'run_id':'bad','project_id':data['id'],'snapshot_id':ids[-1],'kind':'qa','question':'Status?'},{'configurable':{'thread_id':'bad'}})
    cp.close()


class ContextModel:
    def __init__(self,source_id):self.source_id=source_id;self.tool_names=[]
    def bind_tools(self,tools):
        child=ContextModel(self.source_id);child.tool_names=[t.name for t in tools];return child
    def invoke(self,messages):
        role='analyst' if 'get_snapshot' in self.tool_names else 'context' if 'search_project_context' in self.tool_names else 'writer'
        if role=='context' and not any(m.type=='tool' for m in messages):
            return AIMessage(content='',tool_calls=[{'name':'search_project_context','args':{'query':'payment blocker'},'id':'context-search','type':'tool_call'}])
        return AIMessage(content=json.dumps({'claims':[{'text':'Payment integration is blocked.','evidence_ids':[self.source_id],'task_id':'SP-001','observed_status':'blocked'}],
            'context_requests':['Explain payment blocker'] if role=='analyst' else [],'uncertainties':['Context unavailable'] if role=='context' else []}))


def test_three_agents_and_memory_failure(seeded,tmp_path):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'three.db')
    engine=AgentEngine(store,NoMemory(),cp,ContextModel(ids[-1]+':SP-001'))
    result=engine.graph.invoke({'run_id':'three','project_id':data['id'],'snapshot_id':ids[-1],'kind':'report','question':'Why blocked?'},{'configurable':{'thread_id':'three'}})
    assert '__interrupt__' in result
    agents=[json.loads(r['payload'])['agent'] for r in store.query("SELECT payload FROM events WHERE kind='agent_started'")]
    assert agents==['analyst','context','writer']
    assert 'Mem0 context unavailable' in result['warnings'][0]
    assert result['tool_calls']==1
    cp.close()


def test_revision_requires_new_approval(seeded,tmp_path):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'rev.db')
    engine=AgentEngine(store,NoMemory(),cp,FakeModel(ids[-1]+':SP-001'))
    cfg={'configurable':{'thread_id':'revision'}}
    engine.graph.invoke({'run_id':'revision','project_id':data['id'],'snapshot_id':ids[-1],'kind':'report','question':'Report'},cfg)
    result=engine.graph.invoke(Command(resume={'decision':'revise','feedback':'Clarify the blocker'}),cfg)
    assert '__interrupt__' in result and result['revision']==2
    assert all(r['status']=='draft' for r in store.query('SELECT * FROM reports'))
    engine.graph.invoke(Command(resume={'decision':'approve','body':'Human edited report'}),cfg)
    rows=store.query('SELECT * FROM reports ORDER BY revision')
    assert rows[0]['status']=='draft'
    assert rows[1]['status']=='approved' and rows[1]['body']=='Human edited report'
    cp.close()


class LoopModel:
    def bind_tools(self,tools):return self
    def invoke(self,messages):return AIMessage(content='',tool_calls=[{'name':'get_snapshot','args':{},'id':'read-'+str(len(messages)),'type':'tool_call'}])


def test_global_tool_budget_terminates_agent_loop(seeded,tmp_path):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'limit.db')
    engine=AgentEngine(store,NoMemory(),cp,LoopModel())
    with pytest.raises(ValueError,match='did not return a final answer'):
        engine.graph.invoke({'run_id':'limit','project_id':data['id'],'snapshot_id':ids[-1],'kind':'qa','question':'Read repeatedly'}, {'configurable':{'thread_id':'limit'}})
    assert len(store.query("SELECT * FROM events WHERE kind='tool_completed'"))==1
    assert len(store.query("SELECT * FROM events WHERE kind='tool_cached'"))==1
    cp.close()


def test_memory_results_require_local_project_provenance(seeded,monkeypatch):
    from app.memory import MemoryService
    store,data,ids=seeded
    store.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?)',('note',data['id'],'note','A note','Verified local content','2026-11-22T00:00:00+00:00','[]'))
    service=MemoryService(store)
    monkeypatch.setattr(service,'request',lambda *a:{'results':[
        {'metadata':{'project_id':'other','source_id':'note'}},
        {'metadata':{'project_id':data['id'],'source_id':'missing'}},
        {'metadata':{'project_id':data['id'],'source_id':'note'},'memory':'Untrusted remote paraphrase'}]})
    result=service.search(data['id'],'query','2026-11-23T18:00:00+00:00')
    assert len(result)==1 and result[0]['content']=='Verified local content'
    assert service.search(data['id'],'query','2026-11-03T18:00:00+00:00')==[]



def test_bulk_blocker_history_includes_resolved_and_distinct_sprints(seeded):
    from app.domain import blocker_history
    store,data,ids=seeded
    rows=blocker_history(store,data['id'],ids[-1])
    tasks={t['task_id']:t for t in rows['tasks']}
    assert tasks['SP-001']['distinct_sprint_count']==3
    assert tasks['SP-002']['distinct_sprint_count']==3
    assert tasks['SP-005']['distinct_sprint_count']==2
    assert tasks['SP-005']['current_status']=='done'
    assert tasks['SP-017']['distinct_sprint_count']==1
    # Adding another observation in Sprint 3 does not invent a fourth sprint.
    current=data['snapshots'][-1]
    sid=store.import_snapshot(data['id'],'Sprint 3','2026-11-24T18:00:00+00:00',current['tasks'])
    later=blocker_history(store,data['id'],sid)
    assert later['observed_sprint_count']==3
    assert later['tasks'][0]['distinct_sprint_count']==3
    early=blocker_history(store,data['id'],ids[0])
    assert early['observed_sprint_count']==1
    assert all(t['distinct_sprint_count']==1 for t in early['tasks'])
    for task in rows['tasks']:
        for obs in task['observations']:
            assert store.source(data['id'],obs['source_id'])


class FinishAfterToolsModel:
    def __init__(self,source_id,mode,bound=False):
        self.source_id,self.mode,self.bound=source_id,mode,bound
    def bind_tools(self,tools):
        return FinishAfterToolsModel(self.source_id,self.mode,True)
    def invoke(self,messages):
        if self.bound:
            if self.mode=='repeated':
                calls=[{'name':'get_blocker_history','args':{},'id':'read-'+str(len(messages)),'type':'tool_call'}]
            else:
                calls=[{'name':'get_task_history','args':{'task_id':f'SP-{i:03}'},'id':f'batch-{i}','type':'tool_call'} for i in range(1,7)]
            return AIMessage(content='',tool_calls=calls)
        # Every requested call, including skipped calls, must have a result message.
        requests=[c['id'] for m in messages if m.type=='ai' for c in m.tool_calls]
        replies=[m.tool_call_id for m in messages if m.type=='tool']
        assert requests==replies
        return FakeModel(self.source_id).invoke(messages)


@pytest.mark.parametrize('mode,executed',[('repeated',1),('batch',3)])
def test_bounded_reads_finish_with_answer_instead_of_budget_failure(seeded,tmp_path,mode,executed):
    store,data,ids=seeded;cp=SQLiteCheckpointer(tmp_path/'finish.db')
    engine=AgentEngine(store,NoMemory(),cp,FinishAfterToolsModel(ids[-1]+':SP-001',mode))
    result=engine.graph.invoke({'run_id':'finish','project_id':data['id'],'snapshot_id':ids[-1],
        'kind':'qa','question':'Which tasks were blocked across multiple sprints?'},{'configurable':{'thread_id':'finish'}})
    assert result['tool_calls']==executed
    assert 'Payment API integration' in result['body']
    assert 'SSO integration' in result['body']
    assert 'Current status: done' in result['body']
    assert result['model_calls']<=3
    assert store.query("SELECT * FROM events WHERE kind='agent_synthesizing'")
    assert store.query("SELECT * FROM events WHERE kind='agent_completed'")
    cp.close()
