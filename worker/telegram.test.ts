import {test} from 'node:test';
import assert from 'node:assert/strict';
import {statsText,send,TelegramFailure} from './telegram.ts';
test('stats excludes pending results and uses separate market sample',()=>{
 const s=statsText([{created_at:100,stars:5,a:.7,b:.2,market:null,winner:1},{created_at:100,stars:5,a:.7,b:.7,market:.8,winner:0},{created_at:100,stars:1,a:.8,b:.8,market:.8,winner:null}],110);
 assert.match(s,/завершено 2/);assert.match(s,/A 50.0% \(2\)/);assert.match(s,/рынок 0.0% \(1\)/);
});
test('Telegram retry_after survives and transport errors remain uncertain',async()=>{
 const original=globalThis.fetch;
 try {
 globalThis.fetch=async()=>new Response(JSON.stringify({ok:false,parameters:{retry_after:9}}),{status:429});
 await assert.rejects(send('test','1','hi'),(e:any)=>e instanceof TelegramFailure && e.retryAfter===9 && !e.uncertain);
 globalThis.fetch=async()=>{throw new Error('timeout');};
 await assert.rejects(send('test','1','hi'),(e:any)=>e.uncertain);
 } finally {globalThis.fetch=original;}
});
