import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync, readFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {test} from 'node:test';
import {evaluate, neededKeys, heroName} from './model.ts';

const fixtureScript = String.raw`
import copy, gzip, json, math, sqlite3, sys
from pathlib import Path
from model.features import FeatureState, FEATURE_SETS, FEATURE_LABELS, DAY, snapshot_cutoff
from model.package_worker import package
root = Path(sys.argv[1])
cutoff = snapshot_cutoff(1796310900)
state = FeatureState(cutoff - 20*DAY)
base = {'draft': {'radiant': [9,2,7,4,5], 'dire': [1,8,3,10,6]},
        'radiant_team_id': 12, 'dire_team_id': 13, 'patch': '7.40',
        'players': [{'side': side, 'hero_id': hero, 'account_id': 100+hero,
          'lane_role': [1,2,3,3,1][i], 'last_hits_at_10': [60,70,50,5,4][i]}
          for side in ('radiant','dire') for i,hero in enumerate([9,2,7,4,5] if side=='radiant' else [1,8,3,10,6])]}
for period in range(19):
    matches = []
    for game in range(3):
        match = copy.deepcopy(base)
        match.update(start_time=cutoff-(21-period)*DAY, radiant_win=(period+game)%3!=0,
                     patch='7.39' if period<10 else '7.40')
        if game==1: match['players'][0]['account_id']=800
        matches.append(match)
    state._observe_period(cutoff-(20-period)*DAY,matches)
state.cutoff = cutoff
snapshot = state.export(cutoff)
models = {}
for model,names in FEATURE_SETS.items():
    models[model] = {'weights': {name: (i+1)*.27*(-1 if i%2 else 1) for i,name in enumerate(names)},
      'intercept': -.17, 'calibration': {'slope': .8,'intercept': .03,'method':'platt'}}
coefficients = {'schema_version':1,'generated_at':cutoff,'main_model':'players_draft','models':models,
  'feature_labels':FEATURE_LABELS,'stars':{'thresholds':[.5,.55,.6,.7,.8],
  'bands':[{'stars':i+1,'n':200,'accuracy':.51+i*.05,'low_sample':False} for i in range(5)]}}
(root/'coefficients.json').write_text(json.dumps(coefficients))
with gzip.open(root/'feature-state.json.gz','wt') as out: json.dump(snapshot,out)
packaged = package(root, root/'model.sql')
db = sqlite3.connect(':memory:')
sql = (root/'model.sql').read_text()
db.executescript(sql)
db.executescript(sql)
assert db.execute('select count(*) from model_active').fetchone()[0] == 1
assert db.execute('select version from model_active').fetchone()[0] == packaged['version']
assert db.execute('select count(*) from model_entries').fetchone()[0] == packaged['entries']
metadata = json.loads(db.execute('select payload from model_metadata').fetchone()[0])
entries = [[key,json.loads(payload)] for key,payload in db.execute('select key,payload from model_entries')]
cases=[]
for scenario in range(8):
    match=copy.deepcopy(base)
    now=cutoff+(scenario%3)*DAY
    if scenario==1: match['players']=[]
    if scenario==2: match['players'][0]['account_id']=match['players'][5]['account_id']
    if scenario==3: match['players'].append(copy.deepcopy(match['players'][0]))
    if scenario==4:
        match['players'][0]['account_id']=900
        match['patch']='7.41'
    if scenario==5:
        match['patch']=None
        match.pop('radiant_team_id'); match.pop('dire_team_id')
        match['radiant_team_name']='Team Liquid'; match['dire_team_name']='NAVI'
    if scenario==6:
        match['draft']={'radiant':base['draft']['dire'],'dire':base['draft']['radiant']}
        for player in match['players']: player['side']='dire' if player['side']=='radiant' else 'radiant'
    if scenario==7: match['players'][1]['account_id']='4294967295'
    features=state.features(match,now)
    probs={name:1/(1+math.exp(-(m['intercept']+math.fsum(w*features[k] for k,w in m['weights'].items())))) for name,m in models.items()}
    cases.append({'match':match,'now':now,'features':features,'a':probs['players_draft'],'b':probs['draft_only']})
(root/'fixture.json').write_text(json.dumps({'metadata':metadata,'entries':entries,'cases':cases}))
`;

test('selective TypeScript features and probabilities match Python snapshots', () => {
  const root = mkdtempSync(join(tmpdir(), 'pickerbot-parity-'));
  try {
    execFileSync('python3', ['-c', fixtureScript, root], {cwd: process.cwd(), stdio: 'pipe'});
    const fixture = JSON.parse(readFileSync(join(root, 'fixture.json'), 'utf8'));
    const entries = new Map<string, any>(fixture.entries);
    for (const sample of fixture.cases) {
      const keys = neededKeys(sample.match);
      assert.equal(new Set(keys).size, keys.length);
      assert.ok(keys.length <= 322);
      const selective = new Map(keys.filter(k => entries.has(k)).map(k => [k, entries.get(k)]));
      const actual = evaluate(sample.match, fixture.metadata, selective, sample.now);
      for (const [key, expected] of Object.entries(sample.features)) {
        assert.ok(Math.abs(actual.features[key] - Number(expected)) < 1e-12, `${key}: ${actual.features[key]} != ${expected}`);
      }
      assert.ok(Math.abs(actual.a - sample.a) < 1e-12);
      assert.ok(Math.abs(actual.b - sample.b) < 1e-12);
      for (const factor of actual.factors) {
        assert.equal(factor.contribution, factor.coefficient * actual.features[factor.feature]);
        assert.match(factor.text, /[+-]\d+\.\d{4} логарифмических шансов Radiant/);
      }
    }
    const sample = fixture.cases[0];
    assert.throws(() => evaluate(sample.match, fixture.metadata, entries, fixture.metadata.cutoff+72*3600+1), /72/);
    assert.throws(() => evaluate(sample.match, fixture.metadata, entries, fixture.metadata.cutoff-86400), /предшествует/);
    assert.throws(() => neededKeys({...sample.match,draft:{radiant:[1],dire:[]}}), /десяти/);
    const result = evaluate(sample.match, fixture.metadata, entries, fixture.metadata.cutoff+48*3600);
    assert.ok(result.warnings.some(w => w.includes('72')));
    assert.equal(heroName(17, fixture.metadata), 'герой #17');
    assert.equal(heroName(17, {...fixture.metadata,heroes:{'17':'Storm Spirit'}}), 'Storm Spirit');
  } finally { rmSync(root, {recursive:true,force:true}); }
});
