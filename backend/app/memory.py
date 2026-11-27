import json
import httpx
from . import config
from .store import now


class MemoryService:
    def __init__(self, store):
        self.store=store

    def request(self, path, payload):
        if not config.MEM0_KEY:
            raise ValueError('Mem0 is not configured.')
        with httpx.Client(timeout=20) as client:
            response=client.post('https://api.mem0.ai'+path,headers={'Authorization':'Token '+config.MEM0_KEY},json=payload)
            response.raise_for_status()
            return response.json()

    def search(self, project, query, as_of):
        response=self.request('/v3/memories/search/',{'query':query,'filters':{'user_id':'sprintpulse:'+project},'top_k':5})
        items=response.get('results',[]) if isinstance(response,dict) else response
        result=[]
        for item in items:
            metadata=item.get('metadata') or {}
            if metadata.get('project_id')!=project:continue
            source=self.store.source(project,metadata.get('source_id',''))
            if not source or source['occurred_at']>as_of:continue
            result.append({'source_id':source['id'],'title':source['title'],'content':source['content'],'occurred_at':source['occurred_at']})
        return result

    def sync(self, project):
        rows=self.store.query("SELECT s.* FROM sources s LEFT JOIN sync m ON s.id=m.source_id WHERE s.project_id=? AND s.kind!='task' AND (m.status IS NULL OR m.status='failed')",(project,))
        for source in rows:
            self.store.execute('INSERT OR REPLACE INTO sync VALUES(?,?,?,?)',(source['id'],'pending','',now()))
            try:
                result=self.request('/v3/memories/add/',{'messages':[{'role':'user','content':source['content']}],
                    'user_id':'sprintpulse:'+project,'metadata':{'project_id':project,'source_id':source['id'],'occurred_at':source['occurred_at']}})
                self.store.execute('UPDATE sync SET status=?,detail=?,updated_at=? WHERE source_id=?',
                    ('submitted',json.dumps({'accepted':True,'response_type':type(result).__name__}),now(),source['id']))
            except httpx.HTTPStatusError as e:
                # A known rejection can be retried. Do not persist provider response bodies.
                self.store.execute('UPDATE sync SET status=?,detail=?,updated_at=? WHERE source_id=?',
                    ('failed',f'HTTP {e.response.status_code}',now(),source['id']))
            except Exception:
                # Timeout may occur after remote acceptance; never blindly retry.
                self.store.execute('UPDATE sync SET status=?,detail=?,updated_at=? WHERE source_id=?',
                    ('uncertain','Remote acceptance unknown; inspect account before retrying.',now(),source['id']))
        return self.status(project)

    def status(self, project):
        return self.store.query('SELECT s.id,s.title,COALESCE(m.status,\'not_synced\') status,m.detail FROM sources s LEFT JOIN sync m ON s.id=m.source_id WHERE s.project_id=? AND s.kind!=\'task\'',(project,))
