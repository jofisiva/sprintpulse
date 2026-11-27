const test=require('node:test');const assert=require('node:assert/strict');
const ts=require('typescript');const fs=require('fs');const path=require('path');
const js=ts.transpileModule(fs.readFileSync(path.join(__dirname,'../lib/presentation.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText;
const mod={exports:{}};new Function('exports','module',js)(mod.exports,mod);
const {citedSources,sourceLabel,historyAnswer,activityLabel,readableDate}=mod.exports;
test('only cited supporting sources appear, without losing original IDs',()=>{
 assert.deepEqual(citedSources('Fact [abc:SP-001] and [abc:SP-001], unknown [fake]',['abc:SP-001','unused']),['abc:SP-001']);
 assert.equal(sourceLabel('abc:SP-001',[{id:'abc',sprint_id:'Sprint 1',snapshot_at:'2026-11-03T18:00:00+00:00'}]),'SP-001 · Sprint 1 · Nov 3, 2026');
});
const history={observed_sprint_count:3,tasks:[['SP-001',3,'blocked'],['SP-002',3,'blocked'],['SP-005',2,'done'],['SP-017',1,'blocked']].map(([task_id,n,status])=>({task_id,title:task_id,distinct_sprint_count:n,current_status:status,current_source_id:'new:'+task_id,blocked_sprints:['Sprint 1','Sprint 2'],observations:[{source_id:'old:'+task_id,sprint_id:'Sprint 1'}]}))};
test('historical questions include resolved blockers and label current status separately',()=>{
 const answer=historyAnswer('Which tasks were blocked across multiple sprints?',history);
 assert.equal(answer.rows.length,3);assert.equal(answer.active,2);assert.equal(answer.done,1);
 assert.ok(answer.ids.includes('new:SP-005'));
 assert.equal(historyAnswer('Which tasks are still blocked across multiple sprints?',history).rows.length,2);
 assert.equal(historyAnswer('Why were tasks blocked across multiple sprints?',history),null);
 assert.equal(historyAnswer('Which tasks were blocked across multiple sprints?',{...history,observed_sprint_count:1,tasks:[]}).insufficient,true);
});
test('activity uses business wording and answer handoff is not a coordinator label',()=>{
 assert.equal(activityLabel('tool_started','get_blocker_history'),'Checking blocker history');
 assert.equal(activityLabel('agent_synthesizing'),'Preparing your answer');
 assert.equal(activityLabel('handoff',undefined,'answer'),'Answer ready');
 assert.equal(readableDate('2026-11-23T18:00:00+00:00'),'Nov 23, 2026');
});
