import {test} from 'node:test';
import assert from 'node:assert/strict';
import {aggregateStatsText} from './telegram.ts';
test('aggregate statistics retain denominator and star bands',()=>{
const s=aggregateStatsText([{period:'7 дней',stars:5,n:2,a_hits:1,b_hits:2,market_n:1,market_hits:0}]);
assert.match(s,/Игроки 50.0% \(2\)/);assert.match(s,/Драфт 100.0% \(2\)/);assert.match(s,/Рынок 0.0% \(1\)/);assert.match(s,/★★★★★/);
});
