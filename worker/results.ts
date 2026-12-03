interface Env {DB:D1Database;MODEL_UPDATE_SECRET?:string;}
export interface ConfirmedResult {
  match_id:number;league_id:number;radiant_team_id:number;dire_team_id:number;
  outcome:'completed'|'cancelled'|'remade';radiant_win:boolean|null;duration:number|null;
  source:'opendota'|'official';evidence_url:string|null;replacement_match_id:number|null;
}
const positive=(n:any)=>Number.isSafeInteger(n)&&n>0;
export function normalizeResult(row:any):ConfirmedResult|null {
  if(!row||![row.match_id,row.league_id,row.radiant_team_id,row.dire_team_id].every(positive))return null;
  const outcome=row.outcome??'completed',source=row.source??'opendota';
  if(!['completed','cancelled','remade'].includes(outcome)||!['opendota','official'].includes(source))return null;
  const duration=row.duration??null,replacement=row.replacement_match_id??null;
  if(duration!==null&&(!Number.isSafeInteger(duration)||duration<0||duration>7*86400))return null;
  if(replacement!==null&&(!positive(replacement)||replacement===row.match_id||outcome!=='remade'))return null;
  let evidence=row.evidence_url??null;
  if(evidence!==null) {
    if(typeof evidence!=='string'||evidence.length>2000)return null;
    try{const u=new URL(evidence);if(u.protocol!=='https:'||u.username||u.password)return null;}catch{return null;}
  }
  if(outcome==='completed') {if(typeof row.radiant_win!=='boolean')return null;}
  else if(source!=='official'||!evidence||row.radiant_win!=null)return null;
  return {match_id:row.match_id,league_id:row.league_id,radiant_team_id:row.radiant_team_id,dire_team_id:row.dire_team_id,
    outcome,radiant_win:outcome==='completed'?row.radiant_win:null,duration:outcome==='completed'?duration:null,
    source,evidence_url:evidence,replacement_match_id:replacement};
}

/** Compare-and-set protects both frozen predictions and in-flight edit/notification generations. */
export async function applyResults(db:D1Database,rows:ConfirmedResult[],now:number):Promise<number> {
  if(!rows.length)return 0;
  const found=await db.prepare(`SELECT match_id,winner,result_outcome,result_duration,result_payload,result_revision,
    result_generation,result_status,json_extract(payload,'$.match.league_id') league_id,
    json_extract(payload,'$.match.radiant_team_id') radiant_team_id,json_extract(payload,'$.match.dire_team_id') dire_team_id
    FROM predictions WHERE status='sent' AND match_id IN (SELECT value FROM json_each(?))`)
    .bind(JSON.stringify(rows.map(row=>String(row.match_id)))).all<any>();
  const existing=new Map(found.results.map(row=>[row.match_id,row]));
  const updates:D1PreparedStatement[]=[];
  for(const incoming of rows) {
    const old=existing.get(String(incoming.match_id));
    if(!old||['league_id','radiant_team_id','dire_team_id'].some(key=>old[key]!==incoming[key as keyof ConfirmedResult]))continue;
    if(incoming.outcome==='completed' && (['cancelled','remade'].includes(old.result_outcome)
      || (old.winner!==null && old.winner!==Number(incoming.radiant_win))))continue;
    const result={...incoming,duration:incoming.outcome==='completed'?(incoming.duration??old.result_duration):null};
    const payload=JSON.stringify(result);
    if(payload===old.result_payload)continue;
    const changedOutcome=old.result_outcome!==result.outcome;
    const generation=old.result_generation+Number(changedOutcome);
    const newNotification=changedOutcome && !(old.result_outcome===null && old.winner!==null && result.outcome==='completed');
    const notify=newNotification?'queued':old.result_status;
    updates.push(db.prepare(`UPDATE predictions SET winner=?,result_outcome=?,result_duration=?,result_payload=?,
      result_revision=result_revision+1,result_generation=?,result_edit_status='queued',result_status=?,
      result_message_id=CASE WHEN ? THEN NULL ELSE result_message_id END,
      result_confirmed_at=CASE WHEN result_confirmed_at IS NULL OR ? THEN ? ELSE result_confirmed_at END
      WHERE match_id=? AND result_revision=?`)
      .bind(result.outcome==='completed'?Number(result.radiant_win):null,result.outcome,result.duration,payload,
        generation,notify,Number(newNotification),Number(changedOutcome),now,String(result.match_id),old.result_revision));
  }
  if(!updates.length)return 0;
  const results=await db.batch(updates);
  return results.reduce((n,row)=>n+row.meta.changes,0);
}

/** Only trusted feeds may attest official cancellation/remake evidence. Missing API data is never a void. */
export async function resultsApi(request:Request,env:Env):Promise<Response> {
  if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`)return new Response('Forbidden',{status:403});
  if(request.method==='GET') {
    const after=new URL(request.url).searchParams.get('after')??'';
    if(!/^\d{0,16}$/.test(after))return new Response('Invalid cursor',{status:400});
    const rows=await env.DB.prepare(`SELECT match_id,json_extract(payload,'$.match.league_id') league_id,
      json_extract(payload,'$.match.radiant_team_id') radiant_team_id,json_extract(payload,'$.match.dire_team_id') dire_team_id
      FROM predictions WHERE status='sent' AND (result_outcome IS NULL OR (result_outcome='completed' AND result_duration IS NULL))
      AND match_id>? ORDER BY match_id LIMIT 50`).bind(after).all();
    return Response.json(rows.results,{headers:{'Cache-Control':'no-store'}});
  }
  if(request.method!=='POST')return new Response('Method not allowed',{status:405});
  const body=await request.text();
  if(body.length>32000)return new Response('Too large',{status:413});
  let raw:any;
  try {raw=JSON.parse(body);}catch{return new Response('Invalid JSON',{status:400});}
  if(!Array.isArray(raw)||!raw.length||raw.length>25)return new Response('Invalid results',{status:400});
  const rows=raw.map(normalizeResult);
  if(rows.some(row=>row===null)||new Set(raw.map(row=>row.match_id)).size!==raw.length)return new Response('Invalid results',{status:400});
  return Response.json({updated:await applyResults(env.DB,rows as ConfirmedResult[],Math.floor(Date.now()/1000))});
}
