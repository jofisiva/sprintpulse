import csv
import io
import json
from collections import Counter
from datetime import datetime


def timestamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Timestamps must include a timezone.')
    return result


def validate_csv(content):
    if len(content) > 5 * 1024 * 1024:
        raise ValueError('Maximum upload size is 5 MB.')
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    required = {'task_id', 'title', 'status', 'priority', 'sprint_id', 'snapshot_at', 'updated_at'}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError('Required columns: ' + ', '.join(sorted(required)))
    rows = list(reader)
    if not 1 <= len(rows) <= 1000:
        raise ValueError('A CSV must contain between 1 and 1,000 tasks.')
    tasks, ids, identities = [], set(), set()
    for i, row in enumerate(rows, 2):
        r = {k: (v or '').strip() for k, v in row.items() if k}
        if not r['task_id'] or not r['title'] or r['task_id'] in ids:
            raise ValueError(f'Row {i}: missing title or missing/duplicate task ID.')
        if r['status'] not in {'todo', 'in_progress', 'blocked', 'done'}:
            raise ValueError(f'Row {i}: invalid status.')
        if r['priority'] not in {'low', 'medium', 'high', 'critical'}:
            raise ValueError(f'Row {i}: invalid priority.')
        at, updated = timestamp(r['snapshot_at']), timestamp(r['updated_at'])
        if updated > at:
            raise ValueError(f'Row {i}: update occurs after snapshot.')
        if not r['sprint_id']:
            raise ValueError(f'Row {i}: sprint ID is required.')
        if r.get('due_at'):
            timestamp(r['due_at'])
        identities.add((r['sprint_id'], at.isoformat()))
        ids.add(r['task_id'])
        tasks.append({k: r.get(k, '') for k in ['task_id','title','status','priority','owner','updated_at','due_at','description']} |
                     {'dependency_ids': [x.strip() for x in r.get('dependency_ids','').split(';') if x.strip()]})
    if len(identities) != 1:
        raise ValueError('One upload must have one sprint and one snapshot timestamp.')
    for t in tasks:
        if set(t['dependency_ids']) - ids:
            raise ValueError(f'{t["task_id"]}: unknown dependency ID.')
        if t['task_id'] in t['dependency_ids']:
            raise ValueError('A task cannot depend on itself.')
    sprint, at = identities.pop()
    return {'sprint_id': sprint, 'snapshot_at': at, 'tasks': tasks}


def analyze(store, project, sid=None):
    snapshot = store.snapshot(project, sid)
    asof = timestamp(snapshot['snapshot_at'])
    history = store.query('SELECT * FROM snapshots WHERE project_id=? AND snapshot_at<=? ORDER BY snapshot_at',
                          (project, snapshot['snapshot_at']))
    observations = {}
    for h in history:
        for task in json.loads(h['tasks']):
            if task['status'] == 'blocked':
                observations.setdefault(task['task_id'], set()).add(h['sprint_id'])
    tasks = snapshot['tasks']
    task_map = {t['task_id']: t for t in tasks}
    findings = []
    for t in tasks:
        reasons = []
        high = t['priority'] in {'high', 'critical'}
        if t['status'] != 'done':
            if t['status'] == 'blocked':
                count = len(observations.get(t['task_id'], set()))
                reasons.append(f'Blocked; observed blocked in {count} distinct sprint(s)')
            if not t.get('owner'):
                reasons.append('No owner assigned')
            if (asof - timestamp(t['updated_at'])).days >= 7:
                reasons.append('No recorded update for at least 7 days')
            if t.get('due_at') and timestamp(t['due_at']) < asof:
                reasons.append('Past the recorded due date')
            blocked_deps = [d for d in t.get('dependency_ids', []) if task_map.get(d, {}).get('status') == 'blocked']
            if blocked_deps:
                reasons.append('Depends on blocked work: ' + ', '.join(blocked_deps))
        if reasons:
            findings.append({'task_id': t['task_id'], 'title': t['title'], 'status': t['status'], 'owner': t.get('owner') or 'Unassigned',
                             'severity': 'high' if high else 'medium', 'reasons': reasons,
                             'source_id': f'{snapshot["id"]}:{t["task_id"]}',
                             'persistent': t['status'] == 'blocked' and len(observations.get(t['task_id'], set())) >= 2})
    counts = Counter(t['status'] for t in tasks)
    return {'snapshot_id': snapshot['id'], 'sprint_id': snapshot['sprint_id'], 'as_of': snapshot['snapshot_at'],
            'total': len(tasks), 'done': counts['done'], 'blocked': counts['blocked'], 'in_progress': counts['in_progress'],
            'persistent_blockers': sum(f['persistent'] for f in findings), 'findings': findings,
            'tasks': tasks, 'snapshot_count': len(history)}


def task_history(store, project, sid, task_id):
    snap = store.snapshot(project, sid)
    result = []
    for row in store.query('SELECT * FROM snapshots WHERE project_id=? AND snapshot_at<=? ORDER BY snapshot_at', (project,snap['snapshot_at'])):
        for task in json.loads(row['tasks']):
            if task['task_id'] == task_id:
                result.append({'sprint_id':row['sprint_id'],'snapshot_at':row['snapshot_at'],'source_id':row['id']+':'+task_id, **task})
    return result


def dependencies(store, project, sid, task_id):
    tasks = {t['task_id']:t for t in store.snapshot(project,sid)['tasks']}
    result, visited = [], set()
    def visit(key, path):
        if key in path:
            result.append({'task_id':key, 'cycle':True});return
        if key in visited or len(visited) >= 50:
            return
        visited.add(key)
        task = tasks.get(key)
        if task:
            result.append({'task_id':key,'status':task['status'],'source_id':sid+':'+key})
            for child in task.get('dependency_ids',[]): visit(child,path+[key])
    visit(task_id,[])
    return result


def blocker_history(store, project, sid):
    """Bulk blocked observations, including resolved work, through the selected snapshot.

    Count distinct sprint identities, not imports or tool invocations. Sparse
    observations do not establish continuous blocking between dates.
    """
    selected = store.snapshot(project, sid)
    current = {t['task_id']: t for t in selected['tasks']}
    observed = {}
    rows = store.query(
        'SELECT * FROM snapshots WHERE project_id=? AND snapshot_at<=? ORDER BY snapshot_at',
        (project, selected['snapshot_at']))
    for row in rows:
        for task in json.loads(row['tasks']):
            if task['status'] != 'blocked':
                continue
            entry = observed.setdefault(task['task_id'], {
                'task_id': task['task_id'], 'title': task['title'], 'observations': []})
            entry['observations'].append({
                'sprint_id': row['sprint_id'], 'snapshot_at': row['snapshot_at'],
                'source_id': row['id'] + ':' + task['task_id']})
    for task_id, entry in observed.items():
        entry['blocked_sprints'] = sorted({o['sprint_id'] for o in entry['observations']})
        entry['distinct_sprint_count'] = len(entry['blocked_sprints'])
        entry['current_status'] = current.get(task_id, {}).get('status')
        entry['current_source_id'] = sid + ':' + task_id if task_id in current else None
    return {'as_of': selected['snapshot_at'],
            'observed_sprint_count': len({r['sprint_id'] for r in rows}),
            'tasks': sorted(observed.values(), key=lambda t: t['task_id']),
            'coverage_note': 'Observed blocked at dated snapshots; continuous blocking is not established.'}
