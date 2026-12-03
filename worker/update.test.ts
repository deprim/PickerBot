import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {updateModel} from './update.ts';
test('model activation requires all buckets and preserves old version until complete',async()=>{
 const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));
 const adapter:any={prepare(sql:string){const s=db.prepare(sql);let params:any[]=[];return {bind(...v:any[]){params=v;return this;},async first(){return s.get(...params)??null;},async run(){return {meta:{changes:Number(s.run(...params).changes)}};}};},async batch(stmts:any[]){db.exec('BEGIN');try {const results=[];for(const s of stmts)results.push(await s.run());db.exec('COMMIT');return results;}catch(e){db.exec('ROLLBACK');throw e;}}};
 const env={DB:adapter,MODEL_UPDATE_SECRET:'secret'};const version='a'.repeat(32);
 const post=(body:any,secret='secret')=>updateModel(new Request('https://worker.test/admin/model',{method:'POST',headers:{Authorization:'Bearer '+secret},body:JSON.stringify({version,...body})}),env);
 try {
 assert.equal((await post({action:'start'},'bad')).status,403);
 assert.equal((await post({action:'start',entries:2,metadata:{version,storage:'fnv1a8192',cutoff:100}})).status,200);
 assert.equal((await post({action:'batch',rows:[{key:'bucket:1',payload:{hero:[1,2]}}]})).status,200);
 assert.equal((await post({action:'activate'})).status,409);
 assert.equal(db.prepare('SELECT * FROM model_active').get(),undefined);
 assert.equal((await post({action:'batch',rows:[{key:'bucket:2',payload:{hero:[3,4]}}]})).status,200);
 assert.equal((await post({action:'activate'})).status,200);
 assert.equal((db.prepare('SELECT version FROM model_active').get() as any).version,version);
 assert.equal((await post({action:'activate'})).status,200);
 } finally {db.close();}
});
