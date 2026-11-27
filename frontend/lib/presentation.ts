export type BlockerHistory = {tasks:{task_id:string;title:string;distinct_sprint_count:number;blocked_sprints:string[];current_status:string|null;current_source_id:string|null;observations:{source_id:string;sprint_id:string;snapshot_at:string}[]}[];observed_sprint_count:number};
export function citedSources(body:string,allowed:string[]):string[]{
  const valid=new Set(allowed);
  return [...new Set([...body.matchAll(/\[([^\]\n]+)\]/g)].map(m=>m[1]).filter(id=>valid.has(id)))];
}
export function readableDate(value:string):string{
  const parsed=new Date(value);
  return Number.isNaN(parsed.valueOf())?value:parsed.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'UTC'});
}
export function sourceLabel(id:string,snapshots:{id:string;sprint_id:string;snapshot_at:string}[]):string{
  const [snapshot,task]=id.split(':');const match=snapshots.find(s=>s.id===snapshot);
  return task?`${task} · ${match?match.sprint_id+' · '+readableDate(match.snapshot_at):'Task record'}`:id.replaceAll('-',' ');
}
export function historyAnswer(question:string,history?:BlockerHistory){
  // This view is deliberately limited to explicit list questions, not causes or recommendations.
  if(!history||!/\b(which|list|show)\b/i.test(question)||!/\b(blocked|blockers)\b/i.test(question)||!/(multiple|more than one|across.*sprints)/i.test(question)||/\b(why|explain|recommend|cause)\b/i.test(question))return null;
  const currentOnly=/\b(current|currently|still|active)\b/i.test(question);
  const rows=history.tasks.filter(t=>t.distinct_sprint_count>1&&(!currentOnly||t.current_status==='blocked'));
  const active=rows.filter(t=>t.current_status==='blocked').length;
  const done=rows.filter(t=>t.current_status==='done').length;
  const ids=[...new Set(rows.flatMap(t=>[...t.observations.map(o=>o.source_id),...(t.current_source_id?[t.current_source_id]:[])]))];
  return {rows,active,done,ids,currentOnly,insufficient:history.observed_sprint_count<2};
}
export function activityLabel(kind:string,tool?:string,next?:string):string{
  const tools:Record<string,string>={get_snapshot:'Reviewing current sprint',get_blocker_history:'Checking blocker history',compare_sprints:'Comparing sprint progress',get_task_history:'Reviewing task updates',trace_dependencies:'Checking dependencies',search_project_context:'Searching project notes',get_source_records:'Verifying source records'};
  if(kind==='tool_started')return tools[tool||'']||'Reviewing project evidence';
  if(kind==='handoff')return next==='answer'?'Answer ready':next==='context'?'Checking supporting context':next==='writer'?'Preparing the written summary':'Completing the review';
  return ({tool_cached:'Reusing verified evidence',tool_skipped:'Preparing findings from available evidence',agent_synthesizing:'Preparing your answer',run_failed:'Analysis could not finish',review_required:'Ready for your approval'} as Record<string,string>)[kind]||'Reviewing evidence';
}
