export class TelegramFailure extends Error {
  retryAfter: number;
  uncertain: boolean;
  retryable: boolean;
  constructor(message: string, retryAfter = 60, uncertain = false, retryable = true) {
    super(message); this.retryAfter = retryAfter; this.uncertain = uncertain; this.retryable=retryable;
  }
}
async function telegram(token:string,method:string,payload:any,editing=false):Promise<any> {
  let response:Response;
  try {
    response=await fetch(`https://api.telegram.org/bot${token}/${method}`,{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(10000),
    });
  }catch{throw new TelegramFailure('Telegram transport outcome unknown',60,true);}
  let body:any;
  try{body=await response.json();}catch{throw new TelegramFailure('Telegram response outcome unknown',60,true);}
  if(!body.ok) {
    const code=Number(body.error_code)||response.status;
    if(editing && code===400 && /message is not modified/i.test(body.description??''))return;
    throw new TelegramFailure('Telegram rejected message',body.parameters?.retry_after??60,code>=500,code===429||code>=500);
  }
  return body.result;
}
export async function send(token:string,chat:string,text:string,reply?:number,html=false,strictReply=false):Promise<number> {
  const result=await telegram(token,'sendMessage',{chat_id:chat,text,parse_mode:html?'HTML':undefined,
    link_preview_options:{is_disabled:true},reply_parameters:reply?{message_id:reply,allow_sending_without_reply:!strictReply}:undefined});
  if(!Number.isSafeInteger(result?.message_id)||result.message_id<=0)throw new TelegramFailure('Telegram message ID missing',60,true);
  return result.message_id;
}
export async function edit(token:string,chat:string,messageId:number,text:string):Promise<void> {
  await telegram(token,'editMessageText',{chat_id:chat,message_id:messageId,text,parse_mode:'HTML',link_preview_options:{is_disabled:true}},true);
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
  const lines=['📊 <b>Статистика прогнозов</b>'];
  for(const period of ['7 дней','30 дней','Всё время']) {
    const group=rows.filter(r=>r.period===period);
    const total={n:0,a_hits:0,b_hits:0,market_n:0,market_hits:0};
    for(const row of group) for(const key of Object.keys(total)) (total as any)[key]+=row[key] ?? 0;
    lines.push(`\n<b>${period}</b> · завершено ${total.n}`);
    if(!total.n) {lines.push('Пока нет результатов');continue;}
    for(const row of [{...total,stars:0},...group]) {
      const p=(hits:number,n:number)=>n?`${(100*hits/n).toFixed(1)}% (${n})`:'нет данных';
      if(!row.stars)lines.push(`Игроки + драфт: <b>${p(row.a_hits,row.n)}</b>`,
        `Только драфт: <b>${p(row.b_hits,row.n)}</b>`,`Polymarket: <b>${p(row.market_hits,row.market_n)}</b>`);
      else lines.push(`${'★'.repeat(row.stars)} · Игроки ${p(row.a_hits,row.n)} · Драфт ${p(row.b_hits,row.n)} · Рынок ${p(row.market_hits,row.market_n)}`);
    }
  }
  lines.push('\n<i>В скобках — число завершённых матчей. У Polymarket своя выборка.</i>');
  return lines.join('\n');
}
