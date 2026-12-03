import {test} from 'node:test';
import assert from 'node:assert/strict';
import {makeCard} from './messages.ts';
import {send} from './telegram.ts';

test('formatted cards escape provider text and keep uncertainty without exposing raw diagnostics',()=>{
  const match={radiant_team_name:'A < B',dire_team_name:'C & D',map_number:2,delay:180,
    players:[{side:'radiant',name:'<b>player</b>',hero_id:1,account_id:123}]};
  const score={a:.7,b:.6,stars:3,band:{accuracy:.68,n:120,low_sample:false},
    factors:[{label:'Опыт на герое',contribution:.2,text:'technical +0.2000 log odds'}],warnings:['Патч неизвестен: использована общая история']};
  const card=makeCard(match,{title:'Cup & finals'},score,null,{heroes:{1:'Anti-Mage'}});
  assert.ok(card.includes('<b>'));
  assert.ok(card.includes('A &lt; B'));
  assert.ok(card.includes('&lt;b&gt;player&lt;/b&gt;'));
  assert.ok(card.includes('120'));
  assert.ok(card.includes('Патч'));
  assert.ok(!card.includes('technical'));
  assert.ok(!card.includes('123'));
});

test('HTML is opt-in so frozen legacy plaintext cannot be interpreted as markup',async t=>{
  const bodies:any[]=[];
  t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
    bodies.push(JSON.parse(init.body));return Response.json({ok:true,result:{message_id:1}});
  });
  await send('test','1','legacy <player>');
  await send('test','1','<b>new</b>',undefined,true);
  assert.equal(bodies[0].parse_mode,undefined);
  assert.equal(bodies[1].parse_mode,'HTML');
});
