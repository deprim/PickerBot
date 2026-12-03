ALTER TABLE predictions ADD COLUMN result_outcome TEXT;
ALTER TABLE predictions ADD COLUMN result_duration INTEGER;
ALTER TABLE predictions ADD COLUMN result_payload TEXT;
ALTER TABLE predictions ADD COLUMN result_revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE predictions ADD COLUMN result_generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE predictions ADD COLUMN result_edit_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE predictions ADD COLUMN result_confirmed_at INTEGER;
ALTER TABLE predictions ADD COLUMN result_notification_ids TEXT NOT NULL DEFAULT '{}';

-- Existing result replies are already delivered; append the block without notifying twice.
UPDATE predictions SET result_outcome='completed',result_revision=1,result_generation=1,
  result_edit_status='queued',result_notification_ids=CASE WHEN result_message_id IS NOT NULL
    THEN json_object('1',result_message_id) ELSE '{}' END WHERE winner IS NOT NULL AND status='sent';
CREATE INDEX predictions_result_edits ON predictions(status,result_edit_status,created_at);
