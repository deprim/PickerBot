import {edit,send,TelegramFailure} from './telegram.ts';
import {composeCompletion,resultNotification} from './messages.ts';
interface Env {DB:D1Database;TELEGRAM_BOT_TOKEN:string;TELEGRAM_CHANNEL_ID:string;}

/** Execute under the cron lease. Each invocation performs at most one Telegram operation. */
export async function deliverCompletion(env:Env,row:any):Promise<void> {
  const db=env.DB;
  if(!row.message_id) {
    await db.prepare("UPDATE predictions SET result_edit_status='failed',result_status='failed' WHERE match_id=? AND result_revision=?")
      .bind(row.match_id,row.result_revision).run();
    return;
  }
  const data=JSON.parse(row.payload);
  if(['queued','editing'].includes(row.result_edit_status)) {
    const claim=await db.prepare("UPDATE predictions SET result_edit_status='editing' WHERE match_id=? AND result_revision=? AND result_edit_status IN ('queued','editing')")
      .bind(row.match_id,row.result_revision).run();
    if(!claim.meta.changes)return;
    try {
      await edit(env.TELEGRAM_BOT_TOKEN,env.TELEGRAM_CHANNEL_ID,row.message_id,composeCompletion(data,row));
      await db.prepare("UPDATE predictions SET result_edit_status='sent' WHERE match_id=? AND result_revision=? AND result_edit_status='editing'")
        .bind(row.match_id,row.result_revision).run();
    }catch(error) {
      // Repeating an edit is safe even if Telegram applied it before the connection failed.
      const terminal=error instanceof TelegramFailure?!error.retryable&&!error.uncertain:
        error instanceof Error&&error.message==='Frozen card leaves no room for result';
      await db.prepare("UPDATE predictions SET result_edit_status=? WHERE match_id=? AND result_revision=? AND result_edit_status='editing'")
        .bind(terminal?'failed':'queued',row.match_id,row.result_revision).run();
      if(error instanceof TelegramFailure && !terminal)await backoff(env,error.retryAfter);
      console.error('Result edit',terminal?'failed':'will retry');
    }
    return;
  }
  if(row.result_status!=='queued'||!['sent','failed'].includes(row.result_edit_status))return;
  const claim=await db.prepare("UPDATE predictions SET result_status='sending' WHERE match_id=? AND result_generation=? AND result_status='queued' AND result_edit_status IN ('sent','failed')")
    .bind(row.match_id,row.result_generation).run();
  if(!claim.meta.changes)return;
  try {
    const id=await send(env.TELEGRAM_BOT_TOKEN,env.TELEGRAM_CHANNEL_ID,resultNotification(data,row),row.message_id,true,true);
    await db.prepare(`UPDATE predictions SET result_notification_ids=json_set(result_notification_ids,?,?),
      result_message_id=CASE WHEN result_generation=? AND result_status='sending' THEN ? ELSE result_message_id END,
      result_status=CASE WHEN result_generation=? AND result_status='sending' THEN 'sent' ELSE result_status END WHERE match_id=?`)
      .bind(`$."${row.result_generation}"`,id,row.result_generation,id,row.result_generation,row.match_id).run();
  }catch(error) {
    // sendMessage has no idempotency key. Uncertain replies must not be sent again automatically.
    if(error instanceof TelegramFailure && !error.uncertain) {
      await db.prepare("UPDATE predictions SET result_status=? WHERE match_id=? AND result_generation=? AND result_status='sending'")
        .bind(error.retryable?'queued':'failed',row.match_id,row.result_generation).run();
      if(error.retryable)await backoff(env,error.retryAfter);
    }
    console.error('Result notification',error instanceof TelegramFailure&&error.uncertain?'outcome unknown':'failed');
  }
}
async function backoff(env:Env,seconds:number):Promise<void> {
  await env.DB.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)').bind('telegram-backoff','true',Math.ceil(Date.now()/1000+seconds)).run();
}
