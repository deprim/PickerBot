import {test} from 'node:test';
import assert from 'node:assert/strict';
import {refreshCatalog} from './catalog.ts';

test('incremental catalog retains old coverage until a complete scan, then prunes it',async t=>{
  const cache=new Map<string,any>([['events',[{id:'old',active:true}]]]);
  const db:any={prepare(sql:string){return {sql,values:[] as any[],bind(...values:any[]){this.values=values;return this;},
    async all(){return {results:[...cache].map(([key,value])=>({key,payload:JSON.stringify(value)}))};}};},
    async batch(statements:any[]){for(const statement of statements){
      if(statement.sql.startsWith('DELETE'))cache.delete('catalog-state');
      else cache.set(statement.values[0],JSON.parse(statement.values[1]));
    }}};
  let page=0;
  t.mock.method(globalThis,'fetch',async (url:URL)=>{
    assert.equal(url.searchParams.get('after_cursor'),page?String(page):null);
    page++;
    return Response.json({events:[{id:String(page),active:true,markets:[]}],next_cursor:page<3?String(page):null});
  });
  await refreshCatalog(db,1000);
  assert.equal(page,1);
  assert.deepEqual(cache.get('events').map((e:any)=>e.id),['old','1']);
  assert.equal(cache.get('catalog-state').cursor,'1');
  await refreshCatalog(db,1060);
  assert.equal(page,2);
  assert.deepEqual(cache.get('events').map((e:any)=>e.id),['old','1','2']);
  await refreshCatalog(db,1120);
  assert.equal(page,3);
  assert.deepEqual(cache.get('events').map((e:any)=>e.id),['1','2','3']);
  assert.equal(cache.has('catalog-state'),false);
});
