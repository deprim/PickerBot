import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {predict} from './predict.ts';
import {neededKeys,evaluate} from './model.ts';
import {storageKeys} from './storage.ts';
test('D1 selects exact keys from buckets and retains feature parity',async()=>{
 const db=new DatabaseSync(':memory:');db.exec(readFileSync('migrations/0001_bot.sql','utf8'));
 const match={draft:{radiant:[1,2,3,4,5],dire:[6,7,8,9,10]},players:[],patch:''};
 const metadata:any={storage:'fnv1a8192',cutoff:1796267820,params:{day_seconds:86400,daily_cutoff_seconds:11820,half_life_days:180,rate_priors:{hero:[24,18],synergy:[18,16],matchup:[18,16],lane_matchup:[12,12],player_hero:[12,10]},profile_prior:8,player_profile_max_weight:.35,glicko_initial_value:1500,glicko_initial_deviation:350,glicko_inactivity_per_root_day:25},coefficients:{models:{players_draft:{weights:{hero_win_rate:1},intercept:0},draft_only:{weights:{hero_win_rate:1},intercept:0}},stars:{thresholds:[.5,.6,.7,.8,.9],bands:[]}}};
 const raw='rates/hero/|1';const key=storageKeys([raw],metadata)[0];
 db.prepare('INSERT INTO model_entries VALUES(?,?,?)').run('v',key,JSON.stringify({[raw]:[10,8],unrelated:[999,999]}));
 let returned:any[]=[];
 const adapter:any={prepare(sql:string){const s=db.prepare(sql);let params:any[]=[];return {bind(...v:any[]){params=v;return this;},async all(){returned=s.all(...params);return {results:returned};}};}};
 try {
 const actual=await predict(adapter,{version:'v',payload:JSON.stringify(metadata)},match,1796267820);
 const expected=evaluate(match,metadata,new Map([[raw,[10,8]]]),1796267820);
 assert.equal(actual.score.a,expected.a);assert.deepEqual(returned.map(r=>r.key),[raw]);
 } finally {db.close();}
});
