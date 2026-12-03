/** Selective, deterministic runtime for the exported Python feature snapshot. */
type Row = Record<string, any>;
export type Match = Row;
export type Metadata = { coefficients: Row; cutoff: number; params: Row; patch?: string; heroes?: Record<string, string> };
const SIDES = ['radiant', 'dire'];
const MIRROR = [2, 1, 0];
const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
const text = (x: any): string => typeof x === 'string' ? x.trim() : '';
const positive = (x: any): number | undefined => {
  if (typeof x === 'string' && /^[0-9]+$/.test(x)) x = Number(x);
  return Number.isSafeInteger(x) && x > 0 ? x : undefined;
};
const account = (x: any) => { const n = positive(x); return n && n < 4294967295 ? n : undefined; };
const pair = (a: number, b: number) => `${Math.min(a, b)}:${Math.max(a, b)}`;
const lanePair = (a: number, b: number, lane: number) => `${pair(a, b)}:${a < b ? lane : MIRROR[lane]}`;
const aliases: Record<string, string> = {auroragaming:'aurora',innercirclexinsanity:'innercircle',navi:'natusvincere',teamliquid:'liquid',teamspirit:'spirit'};
function teamKey(m: Match, side: string): string {
  const id = positive(m[`${side}_team_id`]);
  if (id) return `id:${id}`;
  const name = text(m[`${side}_team_name`]).normalize('NFKC').toLowerCase().replace(/ß/g, 'ss').replace(/ς/g, 'σ').replace(/[^\p{L}\p{N}]/gu, '');
  return name ? `name:${aliases[name] || name}` : '';
}
function context(match: Match) {
  const draft: Record<string, number[]> = {};
  for (const side of SIDES) draft[side] = [...(match.draft?.[side] || [])].sort((a, b) => a - b);
  const heroes = SIDES.flatMap(s => draft[s]);
  if (SIDES.some(s => draft[s].length !== 5) || heroes.some(h => !Number.isSafeInteger(h) || h <= 0) || new Set(heroes).size !== 10)
    throw new Error('Для прогноза нужен полный драфт из десяти разных героев');
  // Only unambiguous hero assignments and globally unique accounts count.
  const matched: Record<string, Map<number, Row[]>> = Object.fromEntries(SIDES.map(s => [s, new Map()]));
  for (const p of match.players || []) if (draft[p.side]?.includes(p.hero_id)) {
    const bucket = matched[p.side].get(p.hero_id) || [];
    bucket.push(p); matched[p.side].set(p.hero_id, bucket);
  }
  const ids = SIDES.flatMap(s => [...matched[s]].filter(([, ps]) => ps.length === 1).map(([h, ps]) => ({s, h, id: account(ps[0].account_id)})));
  const counts = new Map<number, number>();
  for (const {id} of ids) if (id) counts.set(id, (counts.get(id) || 0) + 1);
  const accounts: Record<string, Map<number, number>> = Object.fromEntries(SIDES.map(s => [s, new Map()]));
  for (const {s, h, id} of ids) if (id && counts.get(id) === 1) accounts[s].set(h, id);
  return {draft, heroes, accounts, patch: text(match.patch).toLowerCase()};
}

/** At most 322 keys for a complete draft; query in chunks of <= 98 keys. */
export function neededKeys(match: Match): string[] {
  const {draft, heroes, accounts, patch} = context(match);
  const keys = new Set<string>();
  const rate = (table: string, key: string) => {
    keys.add(`rates/${table}/|${key}`);
    if (patch) keys.add(`rates/${table}/${patch}|${key}`);
  };
  for (const hero of heroes) { rate('hero', String(hero)); keys.add(`profiles/hero/${hero}`); }
  for (const side of SIDES) {
    for (let i = 0; i < 5; i++) for (let j = i + 1; j < 5; j++) rate('synergy', pair(draft[side][i], draft[side][j]));
    for (const [hero, id] of accounts[side]) {
      rate('player_hero', `${id}:${hero}`);
      keys.add(`profiles/player/${id}`); keys.add(`profiles/player_hero/${id}:${hero}`);
    }
    const key = teamKey(match, side); if (key) keys.add(`teams/${key}`);
  }
  for (const a of draft.radiant) for (const b of draft.dire) {
    rate('matchup', pair(a, b));
    for (let lane = 0; lane < 3; lane++) rate('lane_matchup', lanePair(a, b, lane));
  }
  return [...keys];
}

function permutations(xs: number[]): number[][] {
  return xs.length ? xs.flatMap((x, i) => permutations(xs.filter((_, j) => i !== j)).map(rest => [x, ...rest])) : [[]];
}
const POSITIONS = permutations([0, 1, 2, 3, 4]);
const LABELS: Record<string,string> = {
  hero_win_rate:'История побед героев',hero_matchup:'История встреч героев по разные стороны',
  hero_synergy:'История побед пар героев в одной команде',hero_lane_matchup:'История встреч на предполагаемых линиях по героям',
  hero_position_fit:'Сочетаемость предполагаемых позиций по героям',lineup_lane_matchup:'История встреч на предполагаемых линиях по составу',
  lineup_position_fit:'Сочетаемость предполагаемых позиций по составу',player_hero_win_rate:'История побед игроков на выбранных героях',
  player_hero_experience:'Опыт игроков на выбранных героях',team_rating:'Рейтинг команд с учётом состава',
};

export function evaluate(match: Match, metadata: Metadata, entries: Map<string, any>, now: number) {
  if (!Number.isFinite(now) || !Number.isFinite(metadata.cutoff)) throw new Error('Некорректное время снимка');
  const p = metadata.params;
  const day = p.day_seconds;
  if (!(day > 0) || !(p.half_life_days > 0)) throw new Error('Некорректные параметры модели');
  const cutoff = Math.floor((now - p.daily_cutoff_seconds) / day) * day + p.daily_cutoff_seconds;
  if (cutoff < metadata.cutoff) throw new Error('Прогноз предшествует снимку модели');
  if (now - metadata.cutoff > 72 * 3600) throw new Error('Снимок модели старше 72 часов; публикация прогнозов остановлена');
  const {draft, heroes, accounts, patch} = context(match);
  const decay = 2 ** (-(cutoff - metadata.cutoff) / (p.half_life_days * day));
  const rateEntry = (table: string, context: string, key: string): number[] =>
    (entries.get(`rates/${table}/${context}|${key}`) || [0, 0]).map((v: number) => v * decay);
  const rate = (table: string, key: string): number => {
    const [globalStrength, patchStrength] = p.rate_priors[table];
    const [count, wins] = rateEntry(table, '', key);
    const [pc, pw] = patch ? rateEntry(table, patch, key) : [0, 0];
    const prior = (wins - pw + globalStrength * .5) / (count - pc + globalStrength);
    return (pw + patchStrength * prior) / (pc + patchStrength);
  };
  const profile = (table: string, key: string): number[] =>
    (entries.get(`profiles/${table}/${key}`) || Array(8).fill(0)).map((v: number) => v * decay);
  const heroProfiles = new Map<number, number[]>();
  const lineupProfiles = new Map<number, number[]>();
  for (const side of SIDES) for (const hero of draft[side]) {
    const counts = profile('hero', String(hero));
    const strength = sum(counts.slice(0, 3)) + p.profile_prior;
    let prior = counts.map(c => c / strength);
    heroProfiles.set(hero, prior);
    const id = accounts[side].get(hero);
    if (id) {
      const individual = profile('player', String(id));
      const games = sum(individual.slice(0, 3));
      if (games) {
        const strength = games + p.profile_prior;
        const weight = prior.some(Boolean) ? p.player_profile_max_weight * games / strength : 1;
        prior = prior.map((prob, i) => (1 - weight) * prob + weight * individual[i] / strength);
      }
      const assignment = profile('player_hero', `${id}:${hero}`);
      const strength = sum(assignment.slice(0, 3)) + p.profile_prior;
      prior = prior.map((prob, i) => (assignment[i] + p.profile_prior * prob) / strength);
    }
    lineupProfiles.set(hero, prior);
  }
  const fit = (lineup: number[], profiles: Map<number, number[]>) => {
    const [a,b,c,d,e]=lineup.map(hero=>profiles.get(hero)!);
    let best=-Infinity;
    // Enumerate the same assignments without allocating 120 temporary arrays per fit.
    for(const position of POSITIONS) {
      const value=a[3+position[0]]+b[3+position[1]]+c[3+position[2]]+d[3+position[3]]+e[3+position[4]];
      if(value>best)best=value;
    }
    return best/5;
  };
  const sideFeatures: Record<string, Record<string, number>> = {};
  for (const side of SIDES) {
    const lineup = draft[side];
    const playerKeys = [...accounts[side]].map(([h, id]) => `${id}:${h}`);
    const synergies: number[] = [];
    for (let i = 0; i < 5; i++) for (let j = i + 1; j < 5; j++) synergies.push(rate('synergy', pair(lineup[i], lineup[j])));
    sideFeatures[side] = {
      hero_win_rate: sum(lineup.map(h => rate('hero', String(h)))) / 5,
      hero_synergy: sum(synergies) / 10,
      hero_position_fit: fit(lineup, heroProfiles), lineup_position_fit: fit(lineup, lineupProfiles),
      player_hero_win_rate: sum(playerKeys.map(k => rate('player_hero', k) - .5)) / 5,
      player_hero_experience: sum(playerKeys.map(k => Math.log1p(rateEntry('player_hero', '', k)[0]))) / 5,
    };
  }
  const features: Record<string, number> = Object.fromEntries(Object.entries(sideFeatures.radiant).map(([k, v]) => [k, v - sideFeatures.dire[k]]));
  features.hero_matchup = 0; features.hero_lane_matchup = 0; features.lineup_lane_matchup = 0;
  for (const a of draft.radiant) for (const b of draft.dire) {
    const sign = a < b ? 1 : -1;
    features.hero_matchup += sign * (rate('matchup', pair(a, b)) - .5) / 25;
    for (let lane = 0; lane < 3; lane++) {
      const value = sign * (rate('lane_matchup', lanePair(a, b, lane)) - .5) / 25;
      features.hero_lane_matchup += heroProfiles.get(a)![lane] * heroProfiles.get(b)![MIRROR[lane]] * value;
      features.lineup_lane_matchup += lineupProfiles.get(a)![lane] * lineupProfiles.get(b)![MIRROR[lane]] * value;
    }
  }
  const allPlayers = (match.players || []).filter((x: Row) => SIDES.includes(x.side));
  const rosterCounts = new Map<number, number>();
  for (const player of allPlayers) { const id = account(player.account_id); if (id) rosterCounts.set(id, (rosterCounts.get(id) || 0) + 1); }
  const rating = (side: string): number[] => {
    const known = entries.get(`teams/${teamKey(match, side)}`);
    if (!known) return [p.glicko_initial_value, p.glicko_initial_deviation];
    let [value, deviation, at, oldRoster] = known;
    deviation = Math.min(p.glicko_initial_deviation, Math.sqrt(deviation ** 2 + p.glicko_inactivity_per_root_day ** 2 * (cutoff - at) / day));
    const roster = new Set<number>(allPlayers.filter((x: Row) => x.side === side).map((x: Row) => account(x.account_id)).filter((id: number | undefined): id is number => !!id && rosterCounts.get(id) === 1));
    if (oldRoster.length && roster.size === 5 && (oldRoster.length !== roster.size || oldRoster.some((id: number) => !roster.has(id)))) {
      const fraction = oldRoster.filter((id: number) => roster.has(id)).length / 5;
      value = p.glicko_initial_value + fraction * (value - p.glicko_initial_value);
      deviation = Math.sqrt(fraction ** 2 * deviation ** 2 + (1 - fraction ** 2) * p.glicko_initial_deviation ** 2);
    }
    return [value, deviation];
  };
  const keys = SIDES.map(s => teamKey(match, s));
  features.team_rating = 0;
  if (keys.every(Boolean) && keys[0] !== keys[1]) {
    const [a, b] = SIDES.map(rating);
    const q = Math.log(10) / 400;
    features.team_rating = q * (a[0] - b[0]) / Math.sqrt(1 + 3 * q ** 2 * (a[1] ** 2 + b[1] ** 2) / Math.PI ** 2);
  }
  const coefficients = metadata.coefficients;
  const predict = (name: string) => {
    const model = coefficients.models[name];
    if (!model) throw new Error(`В снимке отсутствует модель ${name}`);
    const logit = model.intercept + sum(Object.entries(model.weights).map(([k, w]) => Number(w) * features[k]));
    if (!Number.isFinite(logit)) throw new Error('Некорректные коэффициенты модели');
    return logit >= 0 ? 1 / (1 + Math.exp(-logit)) : Math.exp(logit) / (1 + Math.exp(logit));
  };
  const a = predict(coefficients.main_model || 'players_draft');
  const b = predict('draft_only');
  const confidence = Math.max(a, 1 - a);
  const stars = 1 + coefficients.stars.thresholds.slice(1).filter((t: number) => confidence >= t).length;
  const band = coefficients.stars.bands.find((row: Row) => row.stars === stars) || null;
  const factors = Object.entries(coefficients.models[coefficients.main_model || 'players_draft'].weights).map(([feature, weight]) => {
    const contribution = Number(weight) * features[feature];
    return {feature, label: coefficients.feature_labels?.[feature] || LABELS[feature] || feature, value: features[feature], coefficient: Number(weight), contribution,
      text: `${coefficients.feature_labels?.[feature] || LABELS[feature] || feature}: ${contribution >= 0 ? '+' : ''}${contribution.toFixed(4)} логарифмических шансов Radiant`};
  }).sort((x, y) => Math.abs(y.contribution) - Math.abs(x.contribution));
  const warnings: string[] = [];
  if (now - metadata.cutoff > 24 * 3600) warnings.push('Снимок модели старше 24 часов; после 72 часов прогнозы останавливаются');
  if (!patch) warnings.push('Патч неизвестен: использована общая история');
  else if (metadata.patch && patch !== metadata.patch) warnings.push('Патч матча отличается от последнего патча снимка');
  if (SIDES.some(s => accounts[s].size !== 5)) warnings.push('Состав известен не полностью: для неизвестных игроков использованы априорные значения');
  if (!heroes.some(h => entries.has(`profiles/hero/${h}`))) warnings.push('Для героев нет истории предполагаемых позиций');
  if (band?.low_sample) warnings.push('В группе звёзд мало независимых исторических прогнозов');
  return {a, b, stars, band, factors, warnings, features};
}

export const heroName = (id: number, metadata: Metadata): string => metadata.heroes?.[String(id)] || `герой #${id}`;
