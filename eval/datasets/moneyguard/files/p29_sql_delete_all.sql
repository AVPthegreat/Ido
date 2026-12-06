-- clean up before the new audit format
DELETE FROM payment_audit_logs;
ALTER TABLE payment_audit_logs ADD COLUMN format_version INTEGER DEFAULT 2;
