import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {resultsApi,normalizeResult} from './results.ts';

test('result sync validates identity, preserves predictions, and cannot overwrite a settled winner',async()=>{
  const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));db.exec(readFileSync('migrations/0002_auto_results.sql','utf8'));
  db.prepare("INSERT INTO predictions(match_id,created_at,stars,a,b,payload,status) VALUES('7',1,3,.6,.4,?,'sent')")
    .run(JSON.stringify({match:{league_id:1,radiant_team_id:2,dire_team_id:3},card:'frozen'}));
  const adapter:any={prepare(sql:string){const s=db.prepare(sql);let params:any[]=[];return {bind(...v:any[]){params=v;return this;},async all(){return {results:s.all(...params)};},async run(){return {meta:{changes:Number(s.run(...params).changes)}};}};},async batch(statements:any[]){return Promise.all(statements.map(s=>s.run()));}};
  const env={DB:adapter,MODEL_UPDATE_SECRET:'test'};
  const post=(rows:any[])=>resultsApi(new Request('https://example/admin/results',{method:'POST',headers:{Authorization:'Bearer test'},body:JSON.stringify(rows)}),env);
  const result={match_id:7,league_id:1,radiant_team_id:2,dire_team_id:3,radiant_win:false};
  try {
    assert.equal((await resultsApi(new Request('https://example/admin/results'),env)).status,403);
    assert.equal((await (await post([{...result,dire_team_id:99}])).json() as any).updated,0);
    assert.equal((await (await post([result])).json() as any).updated,1);
    assert.equal((await (await post([{...result,radiant_win:true}])).json() as any).updated,0);
    db.exec("UPDATE predictions SET result_status='sent',result_edit_status='sent'");
    assert.equal((await (await post([{...result,duration:1234}])).json() as any).updated,1);
    assert.equal((db.prepare('SELECT result_status FROM predictions').get() as any).result_status,'sent');
    assert.equal((await (await post([{...result,duration:1234}])).json() as any).updated,0);
    const row:any=db.prepare('SELECT * FROM predictions').get();
    assert.equal(row.winner,0);assert.equal(row.result_status,'sent');assert.equal(row.a,.6);assert.equal(JSON.parse(row.payload).card,'frozen');
    const remake={...result,outcome:'remade',radiant_win:null,source:'official',evidence_url:'https://organizer.example/decision',replacement_match_id:8};
    assert.equal((await post([{...remake,evidence_url:null}])).status,400);
    assert.equal((await (await post([remake])).json() as any).updated,1);
    const voided:any=db.prepare('SELECT * FROM predictions').get();
    assert.equal(voided.winner,null);assert.equal(voided.result_outcome,'remade');assert.equal(voided.result_status,'queued');
    assert.equal(JSON.parse(voided.result_payload).replacement_match_id,8);
    assert.equal((await (await post([result])).json() as any).updated,0);
    assert.equal((await (await post([remake])).json() as any).updated,0);
    const cancelled={...remake,outcome:'cancelled',replacement_match_id:null};
    assert.equal((await (await post([cancelled])).json() as any).updated,1);
    assert.equal((db.prepare('SELECT count(*) n FROM predictions WHERE winner IS NOT NULL').get() as any).n,0);
    const pending=await resultsApi(new Request('https://example/admin/results',{headers:{Authorization:'Bearer test'}}),env);
    assert.deepEqual(await pending.json(),[]);
  }finally{db.close();}
});

test('short completed maps are not guessed to be remakes, and voids require explicit evidence',()=>{
 const row={match_id:7,league_id:1,radiant_team_id:2,dire_team_id:3,radiant_win:false,duration:0};
 assert.equal(normalizeResult(row)?.outcome,'completed');
 assert.equal(normalizeResult({...row,outcome:'cancelled',radiant_win:null}),null);
 assert.equal(normalizeResult({...row,outcome:'remade',source:'official',radiant_win:null,evidence_url:'https://organizer.example/decision',replacement_match_id:7}),null);
});
