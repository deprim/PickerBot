import {discoverEventPage} from './live.ts';

/** Refresh two catalog pages per minute, retaining prior coverage until a scan completes. */
export async function refreshCatalog(db:D1Database,now:number):Promise<void> {
  const rows=await db.prepare("SELECT key,payload FROM cache WHERE key IN ('events','catalog-state')").all<any>();
  const stored=new Map(rows.results.map(row=>[row.key,JSON.parse(row.payload)]));
  let state:any=stored.get('catalog-state');
  if(!state || state.started<now-1800)state={cursor:null,events:[],pages:0,started:now};
  let complete=false;
  for(let page=0;page<2;page++) {
    const data=await discoverEventPage(state.cursor);
    state.events.push(...data.events);
    state.pages++;
    if(!data.next_cursor || state.pages>=20){complete=true;break;}
    if(data.next_cursor===state.cursor)throw new Error('Catalog cursor did not advance');
    state.cursor=data.next_cursor;
  }
  const events=new Map<string,any>();
  for(const event of [...(complete?[]:stored.get('events') as any[] ?? []),...state.events])events.set(String(event.id),event);
  const active=[...events.values()].filter(e=>e.active!==false && e.closed!==true && e.ended!==true);
  await db.batch([
    db.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind('events',JSON.stringify(active),now+180),
    complete ? db.prepare("DELETE FROM cache WHERE key='catalog-state'")
      : db.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind('catalog-state',JSON.stringify(state),now+1800),
  ]);
}
