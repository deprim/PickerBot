import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {deliverCompletion} from './completion.ts';
import {composeCompletion} from './messages.ts';

function fixture(legacy=false) {
 const db=new DatabaseSync(':memory:');
 for(const name of ['0001_bot','0002_auto_results'])db.exec(readFileSync(`migrations/${name}.sql`,'utf8'));
 const payload=JSON.stringify({card:legacy?'frozen <player>':'<b>Frozen probability 60%</b>',card_format:legacy?undefined:'HTML',
   match:{radiant_team_name:'A',dire_team_name:'B',map_number:2}});
 db.prepare(`INSERT INTO predictions(match_id,created_at,stars,a,b,payload,status,message_id,winner,result_outcome,
   result_duration,result_revision,result_generation,result_edit_status,result_status) VALUES('7',1,3,.6,.4,?,'sent',99,0,'completed',1234,1,1,'queued','queued')`).run(payload);
 const store:any={prepare(sql:string){const s=db.prepare(sql);let params:any[]=[];return {bind(...values:any[]){params=values;return this;},async run(){return {meta:{changes:Number(s.run(...params).changes)}};}};},async batch(statements:any[]){return Promise.all(statements.map(s=>s.run()));}};
 const env={DB:store,TELEGRAM_BOT_TOKEN:'test',TELEGRAM_CHANNEL_ID:'1'};
 const row=()=>db.prepare('SELECT * FROM predictions').get() as any;
 return {db,env,row};
}

test('edit is idempotent, preserves the frozen prediction, then sends one strict reply',async t=>{
 const f=fixture();const requests:any[]=[];
 t.mock.method(globalThis,'fetch',async (url:any,init:any)=>{
  requests.push({url:String(url),...JSON.parse(init.body)});return Response.json({ok:true,result:{message_id:100}});
 });
 try {
  await deliverCompletion(f.env,f.row());
  assert.equal(f.row().result_edit_status,'sent');assert.equal(requests.length,1);
  assert.ok(requests[0].url.endsWith('/editMessageText'));
  assert.ok(requests[0].text.startsWith('<b>Frozen probability 60%</b>\n\n'));
  assert.ok(requests[0].text.includes('20:34'));
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());
  assert.equal(requests.length,2);assert.equal(requests[1].reply_parameters.message_id,99);
  assert.equal(requests[1].reply_parameters.allow_sending_without_reply,false);
  assert.equal(f.row().result_message_id,100);assert.equal(f.row().a,.6);
  assert.equal(JSON.parse(f.row().payload).card,'<b>Frozen probability 60%</b>');
 }finally{f.db.close();}
});

test('ambiguous edits retry safely, including Telegram message-not-modified responses',async t=>{
 const f=fixture();let calls=0;
 t.mock.method(globalThis,'fetch',async()=>{
  calls++;if(calls===1)throw new Error('lost response');
  return calls===2?Response.json({ok:false,error_code:400,description:'Bad Request: message is not modified'},{status:400})
   :Response.json({ok:true,result:{message_id:100}});
 });
 try {
  await deliverCompletion(f.env,f.row());assert.equal(f.row().result_edit_status,'queued');
  await deliverCompletion(f.env,f.row());assert.equal(f.row().result_edit_status,'sent');
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());
  assert.equal(calls,3);assert.equal(f.row().result_status,'sent');
 }finally{f.db.close();}
});

test('an ambiguous notification is held across restarts without sending a duplicate',async t=>{
 const f=fixture();f.db.exec("UPDATE predictions SET result_edit_status='sent'");let calls=0;
 t.mock.method(globalThis,'fetch',async()=>{calls++;throw new Error('lost reply response');});
 try {
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());
  assert.equal(calls,1);assert.equal(f.row().result_status,'sending');
 }finally{f.db.close();}
});

test('legacy result notifications are not repeated when appending to their original plaintext card',async t=>{
 const f=fixture(true);f.db.exec("UPDATE predictions SET result_status='sent',result_message_id=50");let calls=0;
 t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
  calls++;assert.ok(JSON.parse(init.body).text.startsWith('frozen &lt;player&gt;\n\n'));
  return Response.json({ok:true,result:{message_id:99}});
 });
 try{await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());assert.equal(calls,1);assert.equal(f.row().result_message_id,50);}
 finally{f.db.close();}
});

test('a long frozen legacy card gets a compact result without truncating the forecast',()=>{
 const card='x'.repeat(4000);
 const text=composeCompletion({card,match:{radiant_team_name:'A',dire_team_name:'B'.repeat(56)}},
  {winner:0,a:.6,b:.4,market:null,result_outcome:'completed',result_duration:99999});
 assert.ok(text.startsWith(card+'\n\n'));
 assert.ok(text.replace(/<[^>]*>/g,'').length<=4096);
});

test('a process restart after a successful edit can accept not-modified and notify once',async t=>{
 const f=fixture();f.db.exec("UPDATE predictions SET result_edit_status='editing'");let calls=0;
 t.mock.method(globalThis,'fetch',async()=>++calls===1
  ?Response.json({ok:false,error_code:400,description:'message is not modified'},{status:400})
  :Response.json({ok:true,result:{message_id:100}}));
 try{await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());assert.equal(calls,2);}
 finally{f.db.close();}
});

test('metadata arriving during an edit cannot acknowledge an obsolete revision',async t=>{
 const f=fixture();const bodies:any[]=[];
 t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
  bodies.push(JSON.parse(init.body));
  if(bodies.length===1)f.db.exec("UPDATE predictions SET result_revision=2,result_duration=1235,result_edit_status='queued'");
  return Response.json({ok:true,result:{message_id:100}});
 });
 try {
  await deliverCompletion(f.env,f.row());assert.equal(f.row().result_edit_status,'queued');
  await deliverCompletion(f.env,f.row());assert.ok(bodies[1].text.includes('20:35'));
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());assert.equal(bodies.length,3);
 }finally{f.db.close();}
});

test('a permanent deleted-message rejection is terminal and does not create an unthreaded notification',async t=>{
 const f=fixture();const bodies:any[]=[];
 t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
  bodies.push(JSON.parse(init.body));return Response.json({ok:false,error_code:400,description:'message to edit/reply not found'},{status:400});
 });
 try {
  await deliverCompletion(f.env,f.row());assert.equal(f.row().result_edit_status,'failed');
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());
  assert.equal(bodies.length,2);assert.equal(bodies[1].reply_parameters.allow_sending_without_reply,false);
  assert.equal(f.row().result_status,'failed');
 }finally{f.db.close();}
});

test('legacy migration queues only an edit and preserves the existing notification ID',()=>{
 const db=new DatabaseSync(':memory:');
 try {
  db.exec(readFileSync('migrations/0001_bot.sql','utf8'));
  db.exec(`INSERT INTO predictions(match_id,created_at,stars,a,b,payload,status,message_id,winner,result_status,result_message_id)
    VALUES('7',1,3,.6,.4,'{"card":"frozen"}','sent',99,0,'sent',100)`);
  db.exec(readFileSync('migrations/0002_auto_results.sql','utf8'));
  const row:any=db.prepare('SELECT * FROM predictions').get();
  assert.equal(row.message_id,99);assert.equal(row.result_status,'sent');assert.equal(row.result_edit_status,'queued');
  assert.equal(JSON.parse(row.result_notification_ids)['1'],100);assert.equal(row.a,.6);
 }finally{db.close();}
});

test('a late official cancellation during notification cannot be acknowledged by the old reply',async t=>{
 const f=fixture();f.db.exec("UPDATE predictions SET result_edit_status='sent'");const bodies:any[]=[];
 t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
  bodies.push(JSON.parse(init.body));
  if(bodies.length===1)f.db.exec("UPDATE predictions SET result_revision=2,result_generation=2,result_outcome='cancelled',winner=NULL,result_edit_status='queued',result_status='queued',result_message_id=NULL");
  return Response.json({ok:true,result:{message_id:99+bodies.length}});
 });
 try {
  await deliverCompletion(f.env,f.row());
  assert.equal(f.row().result_status,'queued');assert.equal(f.row().result_message_id,null);
  assert.equal(JSON.parse(f.row().result_notification_ids)['1'],100);
  await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());await deliverCompletion(f.env,f.row());
  assert.equal(bodies.length,3);assert.ok(bodies[2].text.includes('Уточнение результата'));
  assert.ok(bodies[2].text.includes('Карта отменена'));assert.equal(f.row().result_status,'sent');
  assert.equal(JSON.parse(f.row().result_notification_ids)['2'],102);
 }finally{f.db.close();}
});
