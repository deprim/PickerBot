import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import app from './index.ts';
function database() {
 const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));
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
  await cron({DB:store});
  const row:any=store.db.prepare('SELECT * FROM predictions').get();
  assert.equal(row.winner,0);assert.equal(row.result_status,'queued');assert.equal(row.a,.6);
  await cron({DB:store});
  assert.equal((store.db.prepare('SELECT result_status FROM predictions').get() as any).result_status,'sent');
 }finally{store.db.close();}
});
