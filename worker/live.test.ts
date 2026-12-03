import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseLiveGame, matchEvent, quotes, fetchJson, fetchResult, discoverEvents, discoverEventPage, ProviderError } from './live.ts';

const now = 1_796_300_000;
function game() {
  return { match_id: '9116267992', league_id: 20635,
    radiant_team: { team_id: 1, team_name: 'NAVI' }, dire_team: { team_id: 2, team_name: 'Aurora Gaming' },
    players: Array.from({ length: 10 }, (_, i) => ({ account_id: i + 100, hero_id: i + 1, team: i < 5 ? 0 : 1 })),
    scoreboard: { duration: 600, radiant: { players: [{ hero_id: 99 }] } },
    delay: 120, radiant_series_wins: 1, dire_series_wins: 0 };
}
function event(map = true, bestOf = 3) {
  return { id: '10', title: `Dota 2: Natus Vincere vs Aurora (BO${bestOf})`, slug: 'dota2-test',
    startTime: new Date((now - 1000) * 1000).toISOString(), active: true, closed: false,
    markets: [{ id: '11', sportsMarketType: map ? 'child_moneyline' : 'moneyline',
      outcomes: '["Aurora", "Natus Vincere"]', clobTokenIds: '["222", "111"]',
      groupItemTitle: 'Game 2 Winner', slug: 'dota2-test-game2' }] };
}

test('Steam parser uses ten real players, ignores casters and stale scoreboard assignments', () => {
  const raw = game();
  raw.players.push({ account_id: 999, hero_id: 99, team: 2 });
  const match = parseLiveGame(raw, now)!;
  assert.equal(match.match_id, 9116267992);
  assert.equal(match.start_time, now - 720);
  assert.equal(match.map_number, 2);
  assert.deepEqual(match.draft.radiant, [1, 2, 3, 4, 5]);
  assert.deepEqual(match.players.map(p => p.player_slot), [0, 1, 2, 3, 4, 128, 129, 130, 131, 132]);
});

test('incomplete drafts, duplicate heroes, duplicate accounts and missing teams are rejected', () => {
  const incomplete = game(); incomplete.players[0].hero_id = 0;
  assert.equal(parseLiveGame(incomplete, now), null);
  const duplicate = game(); duplicate.players[0].hero_id = duplicate.players[1].hero_id;
  assert.equal(parseLiveGame(duplicate, now), null);
  const accounts = game(); accounts.players[0].account_id = accounts.players[1].account_id;
  assert.equal(parseLiveGame(accounts, now), null);
  const names = game(); names.radiant_team.team_name = '';
  assert.equal(parseLiveGame(names, now), null);
});

test('event matching handles aliases and reverses outcome order for radiant/dire', () => {
  assert.deepEqual(matchEvent(parseLiveGame(game(), now)!, [event()]), {
    eventId: '10', marketId: '11', radiantToken: '111', direToken: '222', title: event().title,
    slug: 'dota2-test', mapNumber: 2,
  });
});

test('series-only coverage and a missing current map produce no quote tokens', () => {
  const match = parseLiveGame(game(), now)!;
  const coverage = matchEvent(match, [event(false)])!;
  assert.equal(coverage.eventId, '10');
  assert.equal(coverage.marketId, null);
  assert.equal(coverage.radiantToken, null);
  const wrongMap = event(); wrongMap.markets[0].groupItemTitle = 'Game 1 Winner'; wrongMap.markets[0].slug = 'test-game1';
  assert.equal(matchEvent(match, [wrongMap])!.marketId, null);
});

test('only explicit BO1 series moneyline can represent a map', () => {
  const raw = game(); raw.radiant_series_wins = 0;
  const match = parseLiveGame(raw, now)!;
  assert.equal(matchEvent(match, [event(false, 1)])!.radiantToken, '111');
  assert.equal(matchEvent(match, [event(false, 3)])!.marketId, null);
});

test('ambiguous events, inconsistent map labels and distant series cannot acquire tokens', () => {
  const match = parseLiveGame(game(), now)!;
  assert.equal(matchEvent(match, [event(), { ...event(), id: '12' }]), null);
  const bad = event(); bad.markets[0].slug = 'test-game3';
  assert.equal(matchEvent(match, [bad]), null);
  const distant = event(); distant.startTime = new Date((now - 14 * 3600) * 1000).toISOString();
  assert.equal(matchEvent(match, [distant]), null);
});

test('CLOB quotes use best two-sided levels and provider timestamps, never last trade', async t => {
  const calls: number[] = [];
  t.mock.method(globalThis, 'fetch', async (_url: unknown, init: RequestInit) => {
    const body = JSON.parse(String(init.body)); calls.push(body.length);
    return Response.json(body.map(({ token_id }: any) => ({ asset_id: token_id, timestamp: '1796308075804',
      bids: token_id === '2' ? [] : [{ price: '0.2', size: '4' }, { price: '0.4', size: '2' }],
      asks: [{ price: '0.8', size: '5' }, { price: '0.6', size: '3' }], last_trade_price: '0.99' })));
  });
  const result = await quotes(Array.from({ length: 23 }, (_, i) => String(i + 1)));
  assert.deepEqual(calls, [20, 3]);
  assert.deepEqual(result['1'], { bid: 0.4, ask: 0.6, p: 0.5, at: 1796308075.804 });
  assert.equal(result['2'], undefined);
});

test('429 exposes retry time without revealing the Steam key or provider body', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response('secret details', { status: 429, headers: { 'Retry-After': '120' } }));
  const before = Date.now() / 1000;
  await assert.rejects(fetchJson('https://example.com?key=secret'), (error: unknown) => {
    assert.ok(error instanceof ProviderError); assert.equal(error.status, 429);
    assert.ok(error.retryAt! >= before + 120); assert.ok(!error.message.includes('secret')); return true;
  });
});

test('network exceptions never leak a credential-bearing URL', async t => {
  t.mock.method(globalThis, 'fetch', async () => { throw new Error('https://example.com?key=secret'); });
  await assert.rejects(fetchJson('https://example.com?key=secret'), { message: 'Provider request failed' });
});

test('Gamma discovery compacts records, follows keyset cursors, and stops after four pages', async t => {
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async (url: URL) => {
    calls++;
    assert.equal(url.searchParams.get('series_id'), '10309');
    assert.equal(url.searchParams.get('active'), 'true');
    if (calls > 1) assert.equal(url.searchParams.get('after_cursor'), String(calls - 1));
    return Response.json({ events: [{ ...event(), id: String(calls), description: 'omit me' }], next_cursor: String(calls) });
  });
  const events = await discoverEvents();
  assert.equal(calls, 4); assert.equal(events.length, 4); assert.equal(events[0].description, undefined);
});

test('result provider treats 404 as pending and validates matching identity', async t => {
  const fetchMock = t.mock.method(globalThis, 'fetch', async () => new Response('', { status: 404 }));
  assert.equal(await fetchResult(123), null);
  fetchMock.mock.mockImplementation(async () => Response.json({ match_id: 123, radiant_win: false, leagueid: 42, radiant_team_id: 1, dire_team_id: 2 }));
  assert.deepEqual(await fetchResult(123), { duration:null,match_id: 123, radiant_win: false, league_id: 42, radiant_team_id: 1, dire_team_id: 2 });
  fetchMock.mock.mockImplementation(async () => Response.json({ match_id: 124, radiant_win: true }));
  await assert.rejects(fetchResult(123), /identity mismatch/);
});

test('result requests identify the bot to the public provider',async t=>{
  t.mock.method(globalThis,'fetch',async (_url:any,init:any)=>{
    assert.equal(new Headers(init.headers).get('User-Agent'),'PickerBot/0.1');
    return Response.json({match_id:123,radiant_win:true,leagueid:1,radiant_team_id:2,dire_team_id:3});
  });
  assert.equal((await fetchResult(123))?.radiant_win,true);
});

test('bounded catalog pages discard large metadata and advance through the internal loader', async t => {
  t.mock.method(globalThis,'fetch',async (url:URL)=>{
    assert.equal(url.searchParams.get('limit'),'1');
    assert.equal(url.searchParams.get('after_cursor'),'next');
    assert.ok(url.searchParams.get('start_time_min'));
    return Response.json({events:[{...event(),description:'discard',markets:[...event().markets,{sportsMarketType:'spread'}]}],next_cursor:null});
  });
  const page=await discoverEventPage('next');
  assert.equal(page.events[0].description,undefined);
  assert.equal(page.events[0].markets.length,1);
  const seen:(string|null)[]=[];
  const events=await discoverEvents(async cursor=>{
    seen.push(cursor);
    return cursor===null?{...page,next_cursor:'next'}:page;
  });
  assert.deepEqual(seen,[null,'next']);
  assert.equal(events.length,1);
});
