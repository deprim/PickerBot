import assert from 'node:assert/strict';
import {test} from 'node:test';
import {storageKeys,decodeEntries} from './storage.ts';

const metadata={storage:'fnv1a8192'};
const fixtures=['','rates/hero/|1','profiles/player/123','teams/Тест','🎮/英雄'];
const expected=['bucket:7621','bucket:6349','bucket:6722','bucket:4742','bucket:7369'];

test('bucket storage uses the same UTF-8 FNV1a hash as Python',()=>{
  // Shared literals are also asserted by tests/test_model_packaging.py.
  assert.deepEqual(storageKeys(fixtures,metadata),expected);
});

test('storage lookups deduplicate keys and decode exact entries including collisions',()=>{
  assert.deepEqual(storageKeys(['a','a'],metadata),storageKeys(['a'],metadata));
  assert.deepEqual([...decodeEntries([{key:'bucket:1',payload:JSON.stringify({'a':[1,2],'b':[3,4]})}],metadata)],
    [['a',[1,2]],['b',[3,4]]]);
  assert.deepEqual(storageKeys(['a','a','b'],{}),['a','b']);
  assert.deepEqual([...decodeEntries([{key:'a',payload:'[1,2]'}],{})],[['a',[1,2]]]);
  assert.equal(decodeEntries([],metadata).size,0);
});
