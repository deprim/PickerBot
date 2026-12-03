import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {resultsApi} from './results.ts';

test('result sync validates identity, preserves predictions, and cannot overwrite a settled winner',async()=>{
  const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));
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
    const row:any=db.prepare('SELECT * FROM predictions').get();
    assert.equal(row.winner,0);assert.equal(row.result_status,'queued');assert.equal(row.a,.6);assert.equal(JSON.parse(row.payload).card,'frozen');
  }finally{db.close();}
});
