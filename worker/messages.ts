export const escapeHtml=(value:unknown,max=100):string=>String(value??'').slice(0,max)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const pct=(p:number)=>`${(p*100).toFixed(1)}%`;
const stars=(n:number)=>'★'.repeat(n)+'☆'.repeat(5-n);
const stamp=(at:number)=>new Date(at*1000).toISOString().slice(0,16).replace('T',' ')+' UTC';
const factorLabels:Record<string,string>={
  team_rating:'Сила команд с учётом состава',hero_matchup:'Матчапы героев',hero_synergy:'Связки героев',
  player_hero_win_rate:'Результаты игроков на выбранных героях',player_hero_experience:'Опыт игроков на выбранных героях',
  hero_win_rate:'Результаты героев в прошлых матчах',hero_lane_matchup:'Матчапы героев на предполагаемых линиях',
  hero_position_fit:'Баланс ролей по героям',lineup_lane_matchup:'Матчапы на линиях с учётом игроков',
  lineup_position_fit:'Баланс ролей в составе',
};
function readableWarning(note:string):string {
  if(note.includes('Снимок модели старше'))return 'Данные для прогноза обновлялись больше суток назад.';
  if(note.includes('Патч неизвестен'))return 'Патч матча неизвестен — оценка по общей истории.';
  if(note.includes('Патч матча отличается'))return 'Для этого патча история может быть неполной.';
  if(note.includes('нет истории предполагаемых позиций'))return 'Мало данных о привычных ролях этих героев.';
  return note;
}

export function makeCard(match:any,event:any,score:any,quote:any,metadata:any):string {
  const radiant=escapeHtml(match.radiant_team_name,56),dire=escapeHtml(match.dire_team_name,56);
  const favorite=score.a>=.5?radiant:dire;
  const lines=[`🎮 <b>${radiant} — ${dire}</b>`,
    `<i>${escapeHtml(event.title,100)} · Карта ${match.map_number??'неизвестна'}</i>`,
    '',`🎯 <b>${favorite} · ${pct(Math.max(score.a,1-score.a))}</b>`,
    'Игроки + драфт',`${stars(score.stars)} · уверенность прогноза`,
    `Только драфт: <b>${score.b>=.5?radiant:dire} · ${pct(Math.max(score.b,1-score.b))}</b>`];
  const band=score.band;
  lines.push('',band && !band.low_sample && band.accuracy!==null
    ? `Сбывается <b>${(band.accuracy*100).toFixed(1)} из 100</b> при такой уверенности\nВ истории: ${band.n} матчей`
    : `Мало данных для этой уверенности · в истории ${band?.n??0} матчей`);
  for(const side of ['radiant','dire']) {
    lines.push('',`<b>${side==='radiant'?'🟢':'🔴'} ${side==='radiant'?radiant:dire}</b>`);
    match.players.filter((p:any)=>p.side===side).forEach((p:any,index:number)=>{
      lines.push(`${escapeHtml(p.name||`Игрок ${index+1}`,48)}  ›  ${escapeHtml(metadata.heroes?.[p.hero_id]||'Герой неизвестен',40)}`);
    });
  }
  lines.push('','💡 <b>Что влияет на оценку</b>');
  const factors=score.factors.filter((f:any)=>Number.isFinite(f.contribution)&&Math.abs(f.contribution)>1e-8).slice(0,5);
  for(const factor of factors) lines.push(`• ${escapeHtml(factorLabels[factor.feature]||factor.label,100)} — в пользу ${factor.contribution>0?radiant:dire}`);
  if(!factors.length)lines.push('Недостаточно данных для подробного объяснения.');
  lines.push('','📈 <b>Polymarket</b>');
  if(quote)lines.push(`${radiant}: <b>${pct(quote.p)}</b> · кэф ${(1/quote.p).toFixed(2)}`,
    `${dire}: <b>${pct(1-quote.p)}</b> · кэф ${(1/(1-quote.p)).toFixed(2)}`,`<i>Котировка на ${stamp(quote.at)}</i>`);
  else lines.push('Котировка этой карты недоступна.');
  const notes:string[]=score.warnings.filter((note:string)=>!note.includes('В группе звёзд мало')).map(readableWarning);
  if(match.delay===null)notes.push('Задержка данных матча неизвестна.');
  else if(match.delay>0)notes.push(`Данные матча с задержкой около ${Math.max(1,Math.round(match.delay/60))} мин.`);
  if(match.players.some((p:any)=>!p.name))notes.push('Имена некоторых игроков недоступны.');
  if(notes.length)lines.push('',...notes.map(note=>`<i>ℹ️ ${escapeHtml(note,160)}</i>`));
  return lines.join('\n');
}

export function makeResult(data:any,row:any):string {
  const match=data.match;
  if(row.result_outcome==='cancelled')return '🚫 <b>Карта отменена</b>\nПрогноз не учитывается в статистике.';
  if(row.result_outcome==='remade')return '🔄 <b>Карта переигрывается</b>\nПрогноз по этой карте не учитывается. Переигровка — отдельный матч.';
  const winner=escapeHtml(row.winner?match.radiant_team_name:match.dire_team_name,56);
  const hit=(p:number)=>Number(p>=.5)===row.winner?'✅ Верно':'❌ Не сбылся';
  const lines=['🏁 <b>Матч завершён</b>',
    `${escapeHtml(match.radiant_team_name,56)} — ${escapeHtml(match.dire_team_name,56)} · Карта ${match.map_number??'неизвестна'}`,
    '',`🏆 Победитель: <b>${winner}</b>`,`⏱ Длительность: ${durationText(row.result_duration)}`,'',`Игроки + драфт: <b>${hit(row.a)}</b>`,
    `Только драфт: <b>${hit(row.b)}</b>`];
  if(row.market!==null && row.market!==undefined)lines.push(`Polymarket: <b>${hit(row.market)}</b>`);
  return lines.join('\n');
}

function durationText(seconds:number|null|undefined):string {
  if(seconds===null||seconds===undefined)return 'уточняется';
  const minutes=Math.floor(seconds/60),rest=String(seconds%60).padStart(2,'0');
  return minutes>=60?`${Math.floor(minutes/60)}:${String(minutes%60).padStart(2,'0')}:${rest}`:`${minutes}:${rest}`;
}
function visibleLength(html:string):number {
  return html.replace(/<[^>]*>/g,'').replace(/&(amp|lt|gt|quot|apos|#\d+|#x[0-9a-f]+);/gi,(_,entity:string)=>{
    const named:Record<string,string>={amp:'&',lt:'<',gt:'>',quot:'"',apos:"'"};
    if(named[entity])return named[entity];
    const n=entity.startsWith('#x')?parseInt(entity.slice(2),16):parseInt(entity.slice(1),10);
    return Number.isInteger(n)&&n>=0&&n<=0x10ffff?String.fromCodePoint(n):'?';
  }).length;
}
export function composeCompletion(data:any,row:any):string {
  const prefix=data.card_format==='HTML'?data.card:escapeHtml(data.card,data.card.length);
  const full=makeResult(data,row);
  if(visibleLength(prefix)+2+visibleLength(full)<=4096)return prefix+'\n\n'+full;
  const winner=escapeHtml(row.winner?data.match.radiant_team_name:data.match.dire_team_name,56);
  const hit=(p:number)=>Number(p>=.5)===row.winner?'✅':'❌';
  const short=row.result_outcome==='cancelled'?'🚫 Карта отменена · прогноз не учитывается':
    row.result_outcome==='remade'?'🔄 Переигровка · прогноз не учитывается':
    `🏆 ${winner} · ${row.result_duration==null?'?':durationText(row.result_duration)}\nИгроки ${hit(row.a)} · Драфт ${hit(row.b)}`;
  if(visibleLength(prefix)+2+visibleLength(short)>4096)throw new Error('Frozen card leaves no room for result');
  return prefix+'\n\n'+short;
}
export function resultNotification(data:any,row:any):string {
  const title=`${escapeHtml(data.match.radiant_team_name,56)} — ${escapeHtml(data.match.dire_team_name,56)} · карта ${data.match.map_number??'неизвестна'}`;
  const correction=row.result_generation>1?'Уточнение результата · ':'';
  if(row.result_outcome==='cancelled')return `🚫 ${correction}${title}\nКарта отменена. Прогноз не учитывается.`;
  if(row.result_outcome==='remade')return `🔄 ${correction}${title}\nПереигровка. Прогноз по этой карте не учитывается.`;
  const winner=escapeHtml(row.winner?data.match.radiant_team_name:data.match.dire_team_name,56);
  const hit=(p:number)=>Number(p>=.5)===row.winner?'✅':'❌';
  return `🏁 ${title}\nПобедитель: <b>${winner}</b> · Игроки + драфт ${hit(row.a)} · Только драфт ${hit(row.b)}`;
}
