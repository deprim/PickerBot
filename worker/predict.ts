import {neededKeys,evaluate} from './model.ts';
import {storageKeys,decodeEntries} from './storage.ts';
export async function predict(db:D1Database,active:any,match:any,now:number) {
 const metadata=JSON.parse(active.payload);
 const needed=neededKeys(match);
 if(metadata.storage==='fnv1a8192') {
  // Filter bucket contents inside D1 so Worker decodes only this draft's exact entries.
  const rows=await db.prepare(`SELECT j.key,j.value payload FROM model_entries e,json_each(e.payload) j
    WHERE e.version=? AND e.key IN (SELECT value FROM json_each(?))
    AND j.key IN (SELECT value FROM json_each(?))`)
    .bind(active.version,JSON.stringify(storageKeys(needed,metadata)),JSON.stringify(needed)).all<any>();
  const entries=new Map<string,any>(rows.results.map(row=>[row.key,JSON.parse(row.payload)]));
  return {score:evaluate(match,metadata,entries,now),metadata};
 }
 const storedRows:any[]=[];
 const keys=storageKeys(needed,metadata);
 for(let i=0;i<keys.length;i+=90) {
  const page=keys.slice(i,i+90);
  const rows=await db.prepare(`SELECT key,payload FROM model_entries WHERE version=? AND key IN (${page.map(()=>'?').join(',')})`).bind(active.version,...page).all<any>();
  storedRows.push(...rows.results);
 }
 return {score:evaluate(match,metadata,decodeEntries(storedRows,metadata),now),metadata};
}
