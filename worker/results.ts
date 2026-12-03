interface Env {DB:D1Database;MODEL_UPDATE_SECRET?:string;}
/** Trusted daily reconciliation, with the same identity checks as the live provider. */
export async function resultsApi(request:Request,env:Env):Promise<Response> {
  if(!env.MODEL_UPDATE_SECRET || request.headers.get('Authorization')!==`Bearer ${env.MODEL_UPDATE_SECRET}`)return new Response('Forbidden',{status:403});
  if(request.method==='GET') {
    const after=new URL(request.url).searchParams.get('after')??'';
    if(!/^\d{0,16}$/.test(after))return new Response('Invalid cursor',{status:400});
    const rows=await env.DB.prepare(`SELECT match_id,json_extract(payload,'$.match.league_id') league_id,
      json_extract(payload,'$.match.radiant_team_id') radiant_team_id,json_extract(payload,'$.match.dire_team_id') dire_team_id
      FROM predictions WHERE status='sent' AND winner IS NULL AND result_status='pending' AND match_id>?
      ORDER BY match_id LIMIT 50`).bind(after).all();
    return Response.json(rows.results);
  }
  if(request.method!=='POST')return new Response('Method not allowed',{status:405});
  const body=await request.text();
  if(body.length>32000)return new Response('Too large',{status:413});
  let rows:any;
  try {rows=JSON.parse(body);}catch{return new Response('Invalid JSON',{status:400});}
  const positive=(n:any)=>Number.isSafeInteger(n)&&n>0;
  if(!Array.isArray(rows)||!rows.length||rows.length>25||rows.some(row=>!row||
    ![row.match_id,row.league_id,row.radiant_team_id,row.dire_team_id].every(positive)||typeof row.radiant_win!=='boolean'))return new Response('Invalid results',{status:400});
  const updates=await env.DB.batch(rows.map(row=>env.DB.prepare(`UPDATE predictions SET winner=?,result_status='queued'
    WHERE match_id=? AND status='sent' AND winner IS NULL AND result_status='pending'
    AND json_extract(payload,'$.match.league_id')=? AND json_extract(payload,'$.match.radiant_team_id')=?
    AND json_extract(payload,'$.match.dire_team_id')=?`).bind(Number(row.radiant_win),String(row.match_id),row.league_id,row.radiant_team_id,row.dire_team_id)));
  return Response.json({updated:updates.reduce((n,row)=>n+row.meta.changes,0)});
}
