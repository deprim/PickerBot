/** Live provider boundaries. All timestamps exposed here are Unix seconds. */
export type JsonRecord = Record<string, any>;
export interface LivePlayer {
  player_slot: number; side: 'radiant' | 'dire'; account_id: number; hero_id: number;
  name: string | null;
  lane: null; lane_role: null; last_hits_at_10: null; is_roaming: null;
}
export interface LiveMatch {
  match_id: number; league_id: number; start_time: number; duration: number | null;
  radiant_team_id: number; dire_team_id: number; radiant_team_name: string; dire_team_name: string;
  map_number: number | null; delay: number | null; observed_at: number;
  series_id: number | null; series_type: number | null; radiant_win: null;
  draft: { source: 'players'; actions: never[]; radiant: number[]; dire: number[] };
  players: LivePlayer[]; player_heroes_complete: true;
}
export interface EventLink {
  eventId: string; marketId: string | null; radiantToken: string | null; direToken: string | null;
  title: string; slug: string; mapNumber: number | null;
}
export interface Quote { bid: number; ask: number; p: number; at: number }
export interface MatchResult {
  duration:number|null;
  match_id: number; radiant_win: boolean | null; league_id: number | null;
  radiant_team_id: number | null; dire_team_id: number | null;
}
const object = (v: unknown): JsonRecord => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as JsonRecord : {};
const list = (v: unknown): any[] => Array.isArray(v) ? v : [];
const text = (v: unknown): string => typeof v === 'string' ? v.trim() : '';
function integer(v: unknown, min = 1): number | null {
  if (typeof v === 'string' && /^\d+$/.test(v)) v = Number(v);
  return typeof v === 'number' && Number.isSafeInteger(v) && v >= min ? v : null;
}
function strings(v: unknown): string[] {
  if (typeof v === 'string') { try { v = JSON.parse(v); } catch { return []; } }
  return Array.isArray(v) && v.every(x => typeof x === 'string' && x.trim()) ? v.map(x => x.trim()) : [];
}
const aliases: Record<string, string> = {
  auroragaming: 'aurora', innercirclexinsanity: 'innercircle', navi: 'natusvincere',
  teamliquid: 'liquid', teamspirit: 'spirit',
};
export function canonicalTeam(name: string): string {
  const key = name.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
  return aliases[key] ?? key;
}
function pair(names: string[]): string | null {
  const keys = names.map(canonicalTeam).sort();
  return keys.length === 2 && keys[0] && keys[0] !== keys[1] ? keys.join('|') : null;
}

export function parseLiveGame(raw: unknown, now: number): LiveMatch | null {
  const game = object(raw), radiant = object(game.radiant_team), dire = object(game.dire_team);
  const match_id = integer(game.match_id), league_id = integer(game.league_id);
  const radiant_team_id = integer(radiant.team_id), dire_team_id = integer(dire.team_id);
  const radiant_team_name = text(radiant.team_name), dire_team_name = text(dire.team_name);
  if (!match_id || !league_id || !radiant_team_id || !dire_team_id || radiant_team_id === dire_team_id ||
      !pair([radiant_team_name, dire_team_name]) || !Number.isFinite(now)) return null;
  const players: LivePlayer[] = [];
  const counts = [0, 0];
  // Top-level players own assignments; scoreboard players can be stale during drafts.
  for (const rawPlayer of list(game.players)) {
    const p = object(rawPlayer);
    if (p.team !== 0 && p.team !== 1) continue;
    const account_id = integer(p.account_id), hero_id = integer(p.hero_id);
    if (!account_id || account_id >= 2 ** 32 - 1 || !hero_id) return null;
    const side = p.team === 0 ? 'radiant' : 'dire';
    players.push({ player_slot: (p.team === 0 ? 0 : 128) + counts[p.team]++, side, account_id, hero_id,
      name: text(p.name) || null, lane: null, lane_role: null, last_hits_at_10: null, is_roaming: null });
  }
  if (counts.some(n => n !== 5) || new Set(players.map(p => p.account_id)).size !== 10 ||
      new Set(players.map(p => p.hero_id)).size !== 10) return null;
  const durationValue = object(game.scoreboard).duration;
  const duration = typeof durationValue === 'number' && Number.isFinite(durationValue) ? durationValue : null;
  const delay = integer(game.stream_delay_s ?? game.delay, 0);
  const rw = integer(game.radiant_series_wins, 0), dw = integer(game.dire_series_wins, 0);
  return { match_id, league_id, radiant_team_id, dire_team_id, radiant_team_name, dire_team_name,
    start_time: integer(game.start_time) ?? Math.floor(now - Math.max(duration ?? 0, 0) - (delay ?? 0)),
    duration, delay, observed_at: now, map_number: rw !== null && dw !== null ? rw + dw + 1 : null,
    series_id: integer(game.series_id), series_type: integer(game.series_type, 0), radiant_win: null,
    players: players.sort((a, b) => a.player_slot - b.player_slot), player_heroes_complete: true,
    draft: { source: 'players', actions: [], radiant: players.filter(p => p.side === 'radiant').map(p => p.hero_id),
      dire: players.filter(p => p.side === 'dire').map(p => p.hero_id) } };
}

function marketInfo(raw: unknown, bestOf: number | null) {
  const m = object(raw), type = m.sportsMarketType;
  if (!['moneyline', 'child_moneyline'].includes(type)) return null;
  const outcomes = strings(m.outcomes), tokens = strings(m.clobTokenIds), teams = pair(outcomes);
  const id = typeof m.id === 'number' ? String(integer(m.id) ?? '') : text(m.id);
  if (!id || !teams || tokens.length !== 2 || new Set(tokens).size !== 2 || tokens.some(t => !/^\d+$/.test(t))) return null;
  let number: number | null = null;
  if (type === 'child_moneyline') {
    const label = /^Game (\d+) Winner$/i.exec(text(m.groupItemTitle));
    const slug = /-game(\d+)$/i.exec(text(m.slug));
    if (label && slug && Number(label[1]) !== Number(slug[1])) return null;
    number = integer((label ?? slug)?.[1]);
    if (!number || (bestOf !== null && number > bestOf)) return null;
  }
  return { id, type, outcomes, tokens, teams, number, available: m.closed !== true && m.active !== false && m.acceptingOrders !== false };
}
export function matchEvent(match: LiveMatch, events: unknown[]): EventLink | null {
  return eventMatcher(events)(match);
}
export function eventMatcher(events:unknown[]):(match:LiveMatch)=>EventLink|null {
  // Parse each market once for the whole live batch, rather than once per game.
  const prepared=events.flatMap(raw=>{
    const e = object(raw);
    if (e.active === false || e.closed === true || e.ended === true) return [];
    const start = Date.parse(text(e.startTime)) / 1000;
    const eventId = typeof e.id === 'number' ? String(integer(e.id) ?? '') : text(e.id);
    if (!eventId || !Number.isFinite(start)) return [];
    const bestOf = integer(/\(BO([1-5])\)/i.exec(text(e.title))?.[1]);
    const markets = list(e.markets).map(m => marketInfo(m, bestOf)).filter(m => m !== null);
    const pairs = new Set(markets.map(m => m.teams));
    if (pairs.size !== 1) return [];
    return [{ e, eventId, bestOf, markets, start, teams:[...pairs][0] }];
  });
  return match=>{
  const teams=pair([match.radiant_team_name,match.dire_team_name]);
  if(!teams)return null;
  const candidates=prepared.filter(e=>e.teams===teams && Math.abs(e.start-match.start_time)<=12*3600);
  // Adjacent series between the same teams are deliberately ambiguous.
  if (candidates.length !== 1) return null;
  const { e, eventId, bestOf, markets } = candidates[0];
  let maps = markets.filter(m => match.map_number !== null && m.type === 'child_moneyline' && m.number === match.map_number);
  if (!maps.length && bestOf === 1 && match.map_number === 1) maps = markets.filter(m => m.type === 'moneyline');
  const chosen = maps.length === 1 && maps[0].available ? maps[0] : null;
  const tokens = chosen ? new Map(chosen.outcomes.map((name, i) => [canonicalTeam(name), chosen.tokens[i]])) : null;
  return { eventId, marketId: chosen?.id ?? null,
    radiantToken: tokens?.get(canonicalTeam(match.radiant_team_name)) ?? null,
    direToken: tokens?.get(canonicalTeam(match.dire_team_name)) ?? null,
    title: text(e.title), slug: text(e.slug), mapNumber: match.map_number };
  };
}

export class ProviderError extends Error {
  status: number | null;
  retryAt: number | null;
  constructor(message: string, status: number | null = null, retryAt: number | null = null) {
    super(message); this.name = 'ProviderError'; this.status = status; this.retryAt = retryAt;
  }
}
export async function fetchJson(url: string | URL, init: RequestInit = {}): Promise<any> {
  const timeout = AbortSignal.timeout(10_000);
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
  try {
    const response = await fetch(url, { ...init, signal });
    if (!response.ok) {
      let retryAt: number | null = null;
      if (response.status === 429) {
        const retry = response.headers.get('retry-after');
        const seconds = retry !== null && /^\d+(\.\d+)?$/.test(retry.trim()) ? Number(retry) : NaN;
        const date = retry ? Date.parse(retry) / 1000 : NaN;
        retryAt = Number.isFinite(seconds) ? Date.now() / 1000 + seconds : Number.isFinite(date) ? date : Date.now() / 1000 + 60;
      }
      throw new ProviderError(`Provider HTTP ${response.status}`, response.status, retryAt);
    }
    return await response.json();
  } catch (error) {
    if (error instanceof ProviderError) throw error;
    // Never expose fetch's URL-bearing message (the Steam URL contains a secret).
    throw new ProviderError(signal.aborted ? 'Provider request timed out or cancelled' : 'Provider request failed');
  }
}

export async function fetchLive(steamKey: string): Promise<JsonRecord[]> {
  const url = new URL('https://api.steampowered.com/IDOTA2Match_570/GetLiveLeagueGames/v1/');
  url.searchParams.set('key', steamKey);
  const payload = await fetchJson(url);
  const games = object(payload?.result).games;
  if (!Array.isArray(games)) throw new ProviderError('Steam response has no games array');
  return games;
}

const eventFields = ['id', 'slug', 'title', 'startTime', 'active', 'closed', 'ended'];
const marketFields = ['id', 'slug', 'sportsMarketType', 'outcomes', 'clobTokenIds', 'groupItemTitle', 'active', 'closed', 'acceptingOrders'];
function compact(raw: unknown, fields: string[]): JsonRecord {
  const record = object(raw);
  return Object.fromEntries(fields.filter(key => record[key] !== undefined).map(key => [key, record[key]]));
}
export async function discoverEvents(pageLoader?: (cursor:string|null)=>Promise<any>): Promise<JsonRecord[]> {
  const url = new URL('https://gamma-api.polymarket.com/events/keyset');
  for (const [k, v] of Object.entries({ series_id: '10309', active: 'true', closed: 'false', limit: '100' })) url.searchParams.set(k, v);
  const events = new Map<string, JsonRecord>(), cursors = new Set<string>();
  for (let page = 0; page < (pageLoader ? 20 : 4); page++) {
    const payload = pageLoader ? await pageLoader(url.searchParams.get('after_cursor')) : await fetchJson(url);
    if (!Array.isArray(payload?.events)) throw new ProviderError('Gamma response has no events array');
    for (const raw of payload.events) {
      const event = compact(raw, eventFields);
      if (event.active === false || event.closed === true) continue;
      event.markets = list(object(raw).markets).filter(m => ['moneyline', 'child_moneyline'].includes(object(m).sportsMarketType)).map(m => compact(m, marketFields));
      if (event.id !== undefined) events.set(String(event.id), event);
    }
    const cursor = payload.next_cursor;
    if (cursor === undefined || cursor === null) break;
    if (typeof cursor !== 'string' || !cursor || cursors.has(cursor)) throw new ProviderError('Gamma pagination did not advance');
    cursors.add(cursor); url.searchParams.set('after_cursor', cursor);
  }
  return [...events.values()];
}

export async function discoverEventPage(cursor:string|null):Promise<any> {
  const url=new URL('https://gamma-api.polymarket.com/events/keyset');
  const now=Date.now();
  for(const [key,value] of Object.entries({series_id:'10309',active:'true',closed:'false',limit:'1',
    start_time_min:new Date(now-12*3600000).toISOString(),start_time_max:new Date(now+24*3600000).toISOString()})) url.searchParams.set(key,value);
  if(cursor)url.searchParams.set('after_cursor',cursor);
  const payload=await fetchJson(url);
  if(!Array.isArray(payload?.events))throw new ProviderError('Gamma response has no events array');
  return {events:payload.events.map((raw:any)=>({...compact(raw,eventFields),
    markets:list(object(raw).markets).filter(m=>['moneyline','child_moneyline'].includes(object(m).sportsMarketType)).map(m=>compact(m,marketFields))})),
    next_cursor:payload.next_cursor};
}

function prices(levels: unknown): number[] {
  return list(levels).flatMap(raw => {
    const level = object(raw);
    const numeric = (value: unknown) => typeof value === 'number' || (typeof value === 'string' && /^\d+(?:\.\d+)?$/.test(value));
    if (!numeric(level.price) || !numeric(level.size)) return [];
    const price = Number(level.price), size = Number(level.size);
    return Number.isFinite(price) && price >= 0 && price <= 1 && Number.isFinite(size) && size > 0 ? [price] : [];
  });
}
export async function quotes(tokens: string[]): Promise<Record<string, Quote>> {
  const unique = [...new Set(tokens.filter(t => /^\d+$/.test(t)))];
  const result: Record<string, Quote> = {};
  for (let offset = 0; offset < unique.length; offset += 20) {
    const chunk = unique.slice(offset, offset + 20), wanted = new Set(chunk);
    const books = await fetchJson('https://clob.polymarket.com/books', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(chunk.map(token_id => ({ token_id }))),
    });
    if (!Array.isArray(books)) throw new ProviderError('CLOB response has no books array');
    for (const raw of books) {
      const book = object(raw), token = text(book.asset_id), bids = prices(book.bids), asks = prices(book.asks);
      const timestamp = integer(book.timestamp);
      if (!wanted.has(token) || !timestamp || !bids.length || !asks.length) continue;
      const bid = Math.max(...bids), ask = Math.min(...asks);
      if (bid > ask) continue;
      result[token] = { bid, ask, p: (bid + ask) / 2, at: timestamp / 1000 };
    }
  }
  return result;
}

export async function fetchResult(matchId: number | string): Promise<MatchResult | null> {
  const id = integer(matchId);
  if (!id) throw new ProviderError('Invalid match ID');
  let raw: any;
  try { raw = await fetchJson(`https://api.opendota.com/api/matches/${id}`,{headers:{'User-Agent':'PickerBot/0.1'}}); }
  catch (error) { if (error instanceof ProviderError && error.status === 404) return null; throw error; }
  if (integer(raw?.match_id) !== id) throw new ProviderError('OpenDota match identity mismatch');
  return { duration:integer(raw.duration,0),match_id: id, radiant_win: typeof raw.radiant_win === 'boolean' ? raw.radiant_win : null,
    league_id: integer(raw.leagueid ?? raw.league_id), radiant_team_id: integer(raw.radiant_team_id), dire_team_id: integer(raw.dire_team_id) };
}
