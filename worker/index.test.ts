import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import app from './index.ts';
function database() {
 const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));db.exec(readFileSync('migrations/0002_auto_results.sql','utf8'));
 return {db,prepare(sql:string){const s=db.prepare(sql);let params:any[]=[];return {bind(...v:any[]){params=v;return this;},async first(){return s.get(...params)??null;},async all(){return {results:s.all(...params)};},async run(){return s.columns().length?{results:s.all(...params)}:{meta:{changes:Number(s.run(...params).changes)}};}};},async batch(statements:any[]){return Promise.all(statements.map(s=>s.run()));}};
}
function queued(db:any) {db.exec(`INSERT INTO predictions(match_id,created_at,stars,a,b,payload) VALUES('7',1,3,.6,.4,'{"card":"immutable"}')`);}
async function cron(env:any) {let job:Promise<any>|undefined;await app.scheduled({} as any,{STEAM_WEB_API_KEY:'test',TELEGRAM_BOT_TOKEN:'test',TELEGRAM_CHANNEL_ID:'1',...env},{waitUntil(p:Promise<any>){job=p;}} as any);await job;}
test('concurrent cron delivers queued card once and freezes stored probabilities',async()=>{
 const store=database();queued(store.db);let calls=0;const original=globalThis.fetch;
 globalThis.fetch=async()=>{calls++;return new Response(JSON.stringify({ok:true,result:{message_id:123}}));};
 try {
 await Promise.all([cron({DB:store,TELEGRAM_BOT_TOKEN:'test',TELEGRAM_CHANNEL_ID:'1'}),cron({DB:store,TELEGRAM_BOT_TOKEN:'test',TELEGRAM_CHANNEL_ID:'1'})]);
 assert.equal(calls,1);const row:any=store.db.prepare('SELECT * FROM predictions').get();assert.equal(row.status,'sent');assert.equal(row.message_id,123);assert.equal(row.a,.6);assert.equal(JSON.parse(row.payload).card,'immutable');
 } finally {globalThis.fetch=original;store.db.close();}
});
test('ambiguous send stays sending and subsequent cron cannot duplicate it',async()=>{
 const store=database();queued(store.db);let calls=0;const original=globalThis.fetch;
 globalThis.fetch=async()=>{calls++;throw new Error('timeout');};
 try {await cron({DB:store});await cron({DB:store});assert.equal(calls,1);assert.equal((store.db.prepare('SELECT status FROM predictions').get() as any).status,'sending');}
 finally {globalThis.fetch=original;store.db.close();}
});
test('permanent Telegram rejection leaves a terminal row instead of poisoning queue',async()=>{
 const store=database();queued(store.db);const original=globalThis.fetch;
 globalThis.fetch=async()=>new Response(JSON.stringify({ok:false,error_code:403}),{status:403});
 try {await cron({DB:store});assert.equal((store.db.prepare('SELECT status FROM predictions').get() as any).status,'failed');}
 finally {globalThis.fetch=original;store.db.close();}
});

test('a confirmed result is counted after five minutes without changing frozen probabilities',async t=>{
 const store=database();
 const now=Math.floor(Date.now()/1000);
 store.db.prepare("INSERT INTO predictions(match_id,created_at,stars,a,b,payload,status,message_id) VALUES('7',?,3,.6,.4,?,'sent',99)")
  .run(now-600,JSON.stringify({match:{league_id:1,radiant_team_id:2,dire_team_id:3,radiant_team_name:'A',dire_team_name:'B',map_number:1},card:'frozen'}));
 t.mock.method(globalThis,'fetch',async (url:any)=>String(url).includes('opendota')
  ?Response.json({match_id:7,radiant_win:false,leagueid:1,radiant_team_id:2,dire_team_id:3})
  :Response.json({ok:true,result:{message_id:100}}));
 try {
  await cron({DB:store,RESULTS_ONLY:'true'});
  const row:any=store.db.prepare('SELECT * FROM predictions').get();
  assert.equal(row.winner,0);assert.equal(row.result_status,'queued');assert.equal(row.a,.6);
  await cron({DB:store,RESULTS_ONLY:'true'});
  assert.equal((store.db.prepare('SELECT result_edit_status FROM predictions').get() as any).result_edit_status,'sent');
  await cron({DB:store,RESULTS_ONLY:'true'});
  assert.equal((store.db.prepare('SELECT result_status FROM predictions').get() as any).result_status,'sent');
 }finally{store.db.close();}
});

function settled(store:any) {
 const payload=JSON.stringify({card:'frozen',match:{league_id:1,radiant_team_id:2,dire_team_id:3,radiant_team_name:'A',dire_team_name:'B',map_number:1}});
 store.db.prepare(`INSERT INTO predictions(match_id,created_at,stars,a,b,payload,status,message_id,winner,
   result_outcome,result_duration,result_revision,result_generation,result_edit_status,result_status)
   VALUES('7',1,3,.6,.4,?,'sent',99,0,'completed',1234,1,1,'queued','queued')`).run(payload);
}
test('concurrent cron restarts cannot duplicate the edit or the result reply',async t=>{
 const store=database();settled(store);let calls=0;
 t.mock.method(globalThis,'fetch',async()=>{calls++;return Response.json({ok:true,result:{message_id:100}});});
 try {
  await Promise.all([cron({DB:store,RESULTS_ONLY:'true'}),cron({DB:store,RESULTS_ONLY:'true'})]);assert.equal(calls,1);
  await Promise.all([cron({DB:store,RESULTS_ONLY:'true'}),cron({DB:store,RESULTS_ONLY:'true'})]);assert.equal(calls,2);
  await cron({DB:store,RESULTS_ONLY:'true'});assert.equal(calls,2);
 }finally{store.db.close();}
});
test('Telegram 429 pauses edits and notifications and retries only explicitly rejected operations',async t=>{
 const store=database();settled(store);let calls=0;
 t.mock.method(globalThis,'fetch',async()=>{
  calls++;
  return calls===1||calls===3?Response.json({ok:false,error_code:429,parameters:{retry_after:120}},{status:429})
   :Response.json({ok:true,result:{message_id:100}});
 });
 try {
  await cron({DB:store,RESULTS_ONLY:'true'});await cron({DB:store,RESULTS_ONLY:'true'});assert.equal(calls,1);
  store.db.exec('UPDATE cache SET expires=0');
  await cron({DB:store,RESULTS_ONLY:'true'});assert.equal(calls,2);
  await cron({DB:store,RESULTS_ONLY:'true'});await cron({DB:store,RESULTS_ONLY:'true'});assert.equal(calls,3);
  store.db.exec('UPDATE cache SET expires=0');
  await cron({DB:store,RESULTS_ONLY:'true'});await cron({DB:store,RESULTS_ONLY:'true'});assert.equal(calls,4);
  assert.equal((store.db.prepare('SELECT result_status FROM predictions').get() as any).result_status,'sent');
 }finally{store.db.close();}
});
test('even an old missing API record stays pending rather than becoming a cancellation',async t=>{
 const store=database();settled(store);
 store.db.exec("UPDATE predictions SET winner=NULL,result_outcome=NULL,result_status='pending',result_edit_status='pending'");
 let calls=0;t.mock.method(globalThis,'fetch',async()=>{calls++;return new Response('',{status:404});});
 try {
  await cron({DB:store,RESULTS_ONLY:'true'});await cron({DB:store,RESULTS_ONLY:'true'});
  const row:any=store.db.prepare('SELECT * FROM predictions').get();
  assert.equal(calls,1);assert.equal(row.result_outcome,null);assert.equal(row.result_status,'pending');
 }finally{store.db.close();}
});

test('a result backlog does not block new predictions and its worker needs no Steam key',async t=>{
 const store=database();settled(store);const methods:string[]=[];
 store.db.exec(`INSERT INTO predictions(match_id,created_at,stars,a,b,payload) VALUES('8',2,3,.6,.4,'{"card":"new forecast"}')`);
 t.mock.method(globalThis,'fetch',async (url:any)=>{methods.push(String(url).split('/').pop()!);return Response.json({ok:true,result:{message_id:101}});});
 try {
  await cron({DB:store});assert.deepEqual(methods,['sendMessage']);
  assert.equal((store.db.prepare("SELECT status FROM predictions WHERE match_id='8'").get() as any).status,'sent');
  await cron({DB:store,RESULTS_ONLY:'true',STEAM_WEB_API_KEY:''});
  assert.deepEqual(methods,['sendMessage','editMessageText']);
 }finally{store.db.close();}
});
