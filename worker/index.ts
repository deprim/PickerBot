import {parseLiveGame,eventMatcher,discoverEventPage,fetchLive,quotes,fetchResult,ProviderError} from './live.ts';
import {resultsApi,applyResults,normalizeResult} from './results.ts';
import {deliverCompletion} from './completion.ts';
import {refreshCatalog} from './catalog.ts';
import {send,aggregateStatsText,TelegramFailure} from './telegram.ts';
import heroes from './heroes.json' with {type:'json'};
import {updateModel} from './update.ts';
import {predict} from './predict.ts';
import {makeCard} from './messages.ts';
interface Env { DB:D1Database; SELF:Fetcher; STEAM_WEB_API_KEY:string; TELEGRAM_BOT_TOKEN:string; TELEGRAM_CHANNEL_ID:string; TELEGRAM_WEBHOOK_SECRET:string; MODEL_UPDATE_SECRET?:string; CATALOG_ONLY?:string; RESULTS_ONLY?:string; }
const nowSeconds=()=>Math.floor(Date.now()/1000);
async function internalJson(env:Env,path:string,body:any):Promise<any> {
  const response=await env.SELF.fetch(`https://internal${path}`,{method:'POST',
    headers:{Authorization:`Bearer ${env.MODEL_UPDATE_SECRET}`,'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!response.ok)throw new Error('Internal provider operation failed');
  return response.json();
}
async function cached(env:Env,key:string,ttl:number,loader:()=>Promise<any>):Promise<any> {
  const now=nowSeconds();
  const row=await env.DB.prepare('SELECT payload FROM cache WHERE key=? AND expires>?').bind(key,now).first<any>();
  if(row) return JSON.parse(row.payload);
  const data=await loader();
  await env.DB.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind(key,JSON.stringify(data),now+ttl).run();
  return data;
}
async function deliver(env:Env,row:any):Promise<void> {
  const column='status';
  // Persist the attempt before sending. Ambiguous sends remain for operator reconciliation.
  const claim=await env.DB.prepare(`UPDATE predictions SET ${column}='sending' WHERE match_id=? AND ${column}='queued'`).bind(row.match_id).run();
  if(!claim.meta.changes) return;
  try {
    const data=JSON.parse(row.payload);
    const id=await send(env.TELEGRAM_BOT_TOKEN,env.TELEGRAM_CHANNEL_ID,data.card,undefined,data.card_format==='HTML');
    await env.DB.prepare(`UPDATE predictions SET ${column}='sent',message_id=? WHERE match_id=?`).bind(id,row.match_id).run();
  } catch(error) {
    if(error instanceof TelegramFailure && !error.uncertain) {
      if(!error.retryable) {
        await env.DB.prepare(`UPDATE predictions SET ${column}='failed' WHERE match_id=?`).bind(row.match_id).run();
        return;
      }
      await env.DB.batch([
        env.DB.prepare(`UPDATE predictions SET ${column}='queued' WHERE match_id=?`).bind(row.match_id),
        env.DB.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind('telegram-backoff','true',nowSeconds()+error.retryAfter),
      ]);
    }
    throw error;
  }
}
async function resultTick(env:Env):Promise<void> {
  if(!env.TELEGRAM_BOT_TOKEN||!env.TELEGRAM_CHANNEL_ID)return;
  const now=nowSeconds();
  // Batch independent reads to avoid repeated D1 client serialization costs.
  const [pauses,queue,pendingRows]=await env.DB.batch<any>([
    env.DB.prepare("SELECT 1 FROM cache WHERE key IN ('telegram-backoff','completion-backoff') AND expires>?").bind(now),
    env.DB.prepare("SELECT * FROM predictions WHERE status='sent' AND (result_edit_status IN ('queued','editing') OR (result_status='queued' AND result_edit_status IN ('sent','failed'))) ORDER BY created_at LIMIT 1"),
    env.DB.prepare("SELECT * FROM predictions WHERE status='sent' AND (result_outcome IS NULL OR (result_outcome='completed' AND result_duration IS NULL)) AND created_at<? AND checked_at<? AND NOT EXISTS (SELECT 1 FROM cache WHERE key='result-provider-backoff' AND expires>?) ORDER BY checked_at,created_at LIMIT 1").bind(now-300,now-300,now),
  ]);
  if(pauses.results.length) return;
  const queued=queue.results[0];
  if(queued) {await deliverCompletion(env,queued);return;}
  const pending=pendingRows.results[0];
  if(pending) {
    await env.DB.prepare('UPDATE predictions SET checked_at=? WHERE match_id=?').bind(now,pending.match_id).run();
    let result:any=null;
    try {result=await cached(env,'result:'+pending.match_id,300,()=>fetchResult(pending.match_id));}
    catch(error) {
      if(error instanceof ProviderError && error.status===429)await env.DB.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)')
        .bind('result-provider-backoff','true',Math.ceil(Math.max(now+300,error.retryAt??0))).run();
      console.error('Result provider temporarily unavailable',error instanceof ProviderError?{status:error.status,reason:error.message}:'unknown');
    }
    const confirmed=result&&normalizeResult(result);
    if(confirmed && await applyResults(env.DB,[confirmed],now))return;
  }
}
async function tick(env:Env):Promise<void> {
  if(!env.STEAM_WEB_API_KEY||!env.TELEGRAM_BOT_TOKEN||!env.TELEGRAM_CHANNEL_ID)return;
  const now=nowSeconds();
  const [pauses,queue]=await env.DB.batch<any>([
    env.DB.prepare("SELECT 1 FROM cache WHERE key IN ('telegram-backoff','provider-backoff') AND expires>?").bind(now),
    env.DB.prepare("SELECT * FROM predictions WHERE status='queued' ORDER BY created_at LIMIT 1"),
  ]);
  if(pauses.results.length)return;
  const queued=queue.results[0];
  if(queued){await deliver(env,queued);return;}
  const [models,catalogs,known]=await env.DB.batch<any>([
    env.DB.prepare('SELECT a.version,m.payload FROM model_active a JOIN model_metadata m ON m.version=a.version WHERE a.id=1'),
    env.DB.prepare("SELECT payload FROM cache WHERE key='events' AND expires>?").bind(now),
    env.DB.prepare('SELECT match_id FROM predictions WHERE created_at>?').bind(now-86400),
  ]);
  const active=models.results[0];
  if(!active) return;
  const metadata=JSON.parse(active.payload);
  metadata.heroes=heroes;
  const catalog=catalogs.results[0];
  if(!catalog)return;
  const events=JSON.parse(catalog.payload);
  const matches=await internalJson(env,'/admin/live',{});
  const knownIds=new Set(known.results.map(row=>row.match_id));
  const matchMarket=eventMatcher(events);
  for(const match of matches) {
    if(knownIds.has(String(match.match_id))) continue;
    const event:any=matchMarket(match);
    if(!event) continue;
    // Steam omits patch. Use pooled history and explicitly disclose the missing patch.
    match.patch='';
    const score=await internalJson(env,'/admin/probe',match);
    if(score.version!==active.version)return;
    let quote:any=null;
    if(event.radiantToken && event.direToken) {
      try {
      const books:any=await quotes([event.radiantToken,event.direToken]);
      const a=books instanceof Map?books.get(event.radiantToken):books[event.radiantToken];
      const b=books instanceof Map?books.get(event.direToken):books[event.direToken];
      if(a?.p>0 && b?.p>0 && now-a.at<120 && now-b.at<120 && Math.abs(a.at-b.at)<60) quote={p:a.p/(a.p+b.p),at:Math.min(a.at,b.at)};
      } catch {console.error('Map quote temporarily unavailable');}
    }
    const card=makeCard(match,event,score,quote,metadata);
    const stillActive=await env.DB.prepare('SELECT version FROM model_active WHERE id=1').first<any>();
    if(stillActive?.version!==active.version) return;
    const payload=JSON.stringify({match,event,score,quote,card,card_format:'HTML',model_version:active.version});
    const inserted=await env.DB.prepare('INSERT OR IGNORE INTO predictions(match_id,created_at,stars,a,b,market,payload) VALUES(?,?,?,?,?,?,?)')
      .bind(String(match.match_id),now,score.stars,score.a,score.b,quote?.p ?? null,payload).run();
    if(inserted.meta.changes) await deliver(env,{match_id:String(match.match_id),payload});
    // One new prediction per invocation bounds CPU and requests.
    return;
  }
}
export default {
  async scheduled(_event:ScheduledController,env:Env,ctx:ExecutionContext) {
    ctx.waitUntil((async()=>{
      const now=nowSeconds();
      const expiry=now+300;
      const lease=env.CATALOG_ONLY==='true'?'catalog':env.RESULTS_ONLY==='true'?'results':'cron';
      const claim=await env.DB.prepare("INSERT INTO leases VALUES(?,?) ON CONFLICT(key) DO UPDATE SET expires=excluded.expires WHERE leases.expires<?").bind(lease,expiry,now).run();
      if(!claim.meta.changes) return;
      try {if(env.CATALOG_ONLY==='true')await refreshCatalog(env.DB,now);else if(env.RESULTS_ONLY==='true')await resultTick(env);else await tick(env);}
      catch(error:any) {
        await env.DB.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind(env.RESULTS_ONLY==='true'?'completion-backoff':'provider-backoff','true',now+Math.max(60,(error.retryAt ?? now+60)-now)).run();
        console.error('Scheduled operation failed',error instanceof TelegramFailure?'telegram':error?.name ?? 'provider');
      }
      finally {await env.DB.prepare("DELETE FROM leases WHERE key=? AND expires=?").bind(lease,expiry).run();}
    })());
  },
  async fetch(request:Request,env:Env):Promise<Response> {
    if(new URL(request.url).pathname==='/admin/results/process' && request.method==='POST') {
      if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`)return new Response('Forbidden',{status:403});
      const now=nowSeconds(),expiry=now+300;
      const claim=await env.DB.prepare("INSERT INTO leases VALUES('results',?) ON CONFLICT(key) DO UPDATE SET expires=excluded.expires WHERE leases.expires<?").bind(expiry,now).run();
      if(!claim.meta.changes)return new Response('Busy',{status:409});
      try{await resultTick(env);return Response.json({ok:true});}
      finally{await env.DB.prepare("DELETE FROM leases WHERE key='results' AND expires=?").bind(expiry).run();}
    }
    if(new URL(request.url).pathname==='/admin/results')return resultsApi(request,env);
    if(new URL(request.url).pathname==='/admin/model' && request.method==='POST') return updateModel(request,env);
    if(new URL(request.url).pathname==='/admin/catalog-refresh' && request.method==='POST') {
      if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`) return new Response('Forbidden',{status:403});
      const now=nowSeconds(),expiry=now+300;
      const claim=await env.DB.prepare("INSERT INTO leases VALUES('catalog',?) ON CONFLICT(key) DO UPDATE SET expires=excluded.expires WHERE leases.expires<?").bind(expiry,now).run();
      if(!claim.meta.changes)return new Response('Busy',{status:409});
      try {await refreshCatalog(env.DB,now);return Response.json({ok:true});}
      finally {await env.DB.prepare("DELETE FROM leases WHERE key='catalog' AND expires=?").bind(expiry).run();}
    }
    if(new URL(request.url).pathname==='/admin/live' && request.method==='POST') {
      if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`) return new Response('Forbidden',{status:403});
      const now=nowSeconds();
      return Response.json((await fetchLive(env.STEAM_WEB_API_KEY)).map(game=>parseLiveGame(game,now)).filter(Boolean));
    }
    if(new URL(request.url).pathname==='/admin/catalog' && request.method==='POST') {
      if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`) return new Response('Forbidden',{status:403});
      const {cursor}=await request.json() as any;
      if(cursor!==null && (typeof cursor!=='string' || cursor.length>2000)) return new Response('Invalid cursor',{status:400});
      return Response.json(await discoverEventPage(cursor));
    }
    if(new URL(request.url).pathname==='/admin/probe' && request.method==='POST') {
      if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`) return new Response('Forbidden',{status:403});
      const body=await request.text();
      if(body.length>32000) return new Response('Too large',{status:413});
      const active=await env.DB.prepare('SELECT a.version,m.payload FROM model_active a JOIN model_metadata m ON m.version=a.version WHERE a.id=1').first<any>();
      if(!active)return new Response('Model pending',{status:503});
      const {score}=await predict(env.DB,active,JSON.parse(body),nowSeconds());
      return Response.json({...score,version:active.version});
    }
    if(new URL(request.url).pathname!=='/telegram' || request.method!=='POST') return new Response('PickerBot');
    if(!env.TELEGRAM_WEBHOOK_SECRET || request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET) return new Response('Forbidden',{status:403});
    const update:any=await request.json();
    const message=update.message ?? update.channel_post;
    if(!Number.isSafeInteger(update.update_id) || !message?.text?.match(/^\/stats(?:@\w+)?(?:\s|$)/)) return new Response('OK');
    const claimed=await env.DB.prepare('INSERT OR IGNORE INTO updates VALUES(?,?)').bind(update.update_id,nowSeconds()).run();
    if(!claimed.meta.changes) return new Response('OK');
    const now=nowSeconds();
    const rows=await env.DB.prepare(`WITH periods(period,cutoff) AS (VALUES ('7 дней',?),('30 дней',?),('Всё время',0))
      SELECT period,stars,COUNT(*) n,SUM((a>=0.5)=winner) a_hits,SUM((b>=0.5)=winner) b_hits,
      COUNT(market) market_n,SUM(CASE WHEN market IS NOT NULL THEN (market>=0.5)=winner ELSE 0 END) market_hits
      FROM predictions JOIN periods ON created_at>=cutoff
      WHERE status='sent' AND winner IS NOT NULL GROUP BY period,stars`).bind(now-7*86400,now-30*86400).all<any>();
    await send(env.TELEGRAM_BOT_TOKEN,String(message.chat.id),aggregateStatsText(rows.results),undefined,true);
    return new Response('OK');
  },
};
