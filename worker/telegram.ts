export class TelegramFailure extends Error {
  retryAfter: number;
  uncertain: boolean;
  retryable: boolean;
  constructor(message: string, retryAfter = 60, uncertain = false, retryable = true) {
    super(message); this.retryAfter = retryAfter; this.uncertain = uncertain; this.retryable=retryable;
  }
}
export async function send(token: string, chat: string, text: string, reply?: number): Promise<number> {
  let response: Response;
  try {
    response = await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({chat_id:chat,text,reply_parameters: reply ? {message_id:reply,allow_sending_without_reply:true}:undefined}),
      signal: AbortSignal.timeout(10000),
    });
  } catch { throw new TelegramFailure('Telegram transport outcome unknown', 60, true); }
  let body: any;
  try { body = await response.json(); }
  catch { throw new TelegramFailure('Telegram response outcome unknown',60,true); }
  if (!body.ok) throw new TelegramFailure('Telegram rejected message',body.parameters?.retry_after ?? 60,response.status >= 500,response.status===429 || response.status>=500);
  return body.result.message_id;
}
export function statsText(rows: any[], now: number): string {
  const lines = ['Статистика опубликованных прогнозов'];
  for (const [label,days] of [['7 дней',7],['30 дней',30],['Всё время',Infinity]] as const) {
    const period = rows.filter(r=>r.created_at >= now-days*86400 && r.winner !== null);
    lines.push(`\n${label} · завершено ${period.length}`);
    for (const stars of [0,1,2,3,4,5]) {
      const sample=period.filter(r=>!stars || r.stars===stars);
      if (!sample.length) { if (!stars) lines.push('Пока нет результатов'); continue; }
      const accuracy=(key:string)=> {
        const valid=sample.filter(r=>r[key]!==null);
        const hits=valid.filter(r=>Number(r[key]>=0.5)===r.winner).length;
        return valid.length ? `${(100*hits/valid.length).toFixed(1)}% (${valid.length})` : 'нет данных';
      };
      lines.push(`${stars ? '★'.repeat(stars):'Всего'} · A ${accuracy('a')} · B ${accuracy('b')} · рынок ${accuracy('market')}`);
    }
  }
  return lines.join('\n');
}
export function aggregateStatsText(rows:any[]):string {
  const lines=['Статистика опубликованных прогнозов'];
  for(const period of ['7 дней','30 дней','Всё время']) {
    const group=rows.filter(r=>r.period===period);
    const total={n:0,a_hits:0,b_hits:0,market_n:0,market_hits:0};
    for(const row of group) for(const key of Object.keys(total)) (total as any)[key]+=row[key] ?? 0;
    lines.push(`\n${period} · завершено ${total.n}`);
    if(!total.n) {lines.push('Пока нет результатов');continue;}
    for(const row of [{...total,stars:0},...group]) {
      const p=(hits:number,n:number)=>n?`${(100*hits/n).toFixed(1)}% (${n})`:'нет данных';
      lines.push(`${row.stars?'★'.repeat(row.stars):'Всего'} · A ${p(row.a_hits,row.n)} · B ${p(row.b_hits,row.n)} · рынок ${p(row.market_hits,row.market_n)}`);
    }
  }
  return lines.join('\n');
}
