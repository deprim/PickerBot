/** Authenticated snapshot ingestion for the daily GitHub Actions job. */
export interface ModelEnv {DB:D1Database;MODEL_UPDATE_SECRET?:string;}
export async function updateModel(request:Request,env:ModelEnv):Promise<Response> {
 if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`) return new Response('Forbidden',{status:403});
 const size=Number(request.headers.get('content-length'));
 if(size>250000) return new Response('Too large',{status:413});
 const bodyText=await request.text();
 if(bodyText.length>250000) return new Response('Too large',{status:413});
 let body:any;try {body=JSON.parse(bodyText);}catch{return new Response('Invalid JSON',{status:400});}
 const {version,action}=body;
 if(typeof version!=='string' || !/^[a-f0-9]{32}$/.test(version)) return new Response('Invalid version',{status:400});
 if(action==='start') {
  const metadata=body.metadata;
  if(metadata?.version!==version || metadata?.storage!=='fnv1a8192' || !Number.isInteger(body.entries) || body.entries<1 || body.entries>8192 || !Number.isFinite(metadata.cutoff)) return new Response('Invalid metadata',{status:400});
  const active=await env.DB.prepare('SELECT m.payload FROM model_metadata m JOIN model_active a ON a.version=m.version WHERE a.id=1').first<any>();
  if(active && JSON.parse(active.payload).cutoff>metadata.cutoff) return new Response('Older snapshot',{status:409});
  await env.DB.prepare('INSERT OR REPLACE INTO model_metadata VALUES(?,?)').bind(version,JSON.stringify({...metadata,expected_entries:body.entries})).run();
 } else if(action==='batch') {
  const metadata=await env.DB.prepare('SELECT 1 FROM model_metadata WHERE version=?').bind(version).first();
  if(!metadata || !Array.isArray(body.rows) || body.rows.length<1 || body.rows.length>25) return new Response('Invalid batch',{status:400});
  const statements=[];
  for(const row of body.rows) {
   if(typeof row.key!=='string' || !/^bucket:[0-9]+$/.test(row.key) || Number(row.key.slice(7))>=8192 || typeof row.payload!=='object' || row.payload===null || Array.isArray(row.payload)) return new Response('Invalid bucket',{status:400});
   statements.push(env.DB.prepare('INSERT OR REPLACE INTO model_entries VALUES(?,?,?)').bind(version,row.key,JSON.stringify(row.payload)));
  }
  await env.DB.batch(statements);
 } else if(action==='activate') {
  const metadata=await env.DB.prepare('SELECT payload FROM model_metadata WHERE version=?').bind(version).first<any>();
  const count=await env.DB.prepare('SELECT COUNT(*) n FROM model_entries WHERE version=?').bind(version).first<any>();
  if(!metadata || count.n!==JSON.parse(metadata.payload).expected_entries) return new Response('Incomplete model',{status:409});
  await env.DB.prepare('INSERT INTO model_active VALUES(1,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version').bind(version).run();
  // Prune after activation. In-flight readers recheck the active version before storing a forecast.
  await env.DB.batch([
   env.DB.prepare('DELETE FROM model_entries WHERE version!=?').bind(version),
   env.DB.prepare('DELETE FROM model_metadata WHERE version!=?').bind(version),
  ]);
 } else return new Response('Invalid action',{status:400});
 return Response.json({ok:true,version});
}
