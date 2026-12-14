-- =============================================================
-- LedgerCore - Remote Synthetic Demo Database Installation
-- Run from the repository root in a MySQL client that supports SOURCE.
-- FRESH, DISPOSABLE DATABASE ONLY: 001_core_tables.sql drops and
-- recreates ledgercore. This is not an upgrade or recovery script.
-- =============================================================

-- 1. Create database
CREATE DATABASE IF NOT EXISTS ledgercore
CHARACTER SET utf8mb4
COLLATE utf8mb4_0900_ai_ci;

USE ledgercore;

-- 2. Base schema and shared objects
SOURCE db/00_shared/001_core_tables.sql;
SOURCE db/00_shared/009_starting_data.sql;
SOURCE db/00_shared/040_a2_transactions_ledger.sql;

-- 3. Authentication and session routines
SOURCE db/20_group_b/201_sp_sign_up_log_in.sql;

-- 4. Group A procedures (numerical dependency order)
SOURCE db/10_group_a/101_sp_post_entries.sql;
SOURCE db/10_group_a/102_sp_deposit_withdraw.sql;
SOURCE db/10_group_a/103_sp_transfer_intra.sql;
SOURCE db/10_group_a/104_sp_transfer_inter.sql;
SOURCE db/10_group_a/105_sp_run_settlement.sql;
SOURCE db/10_group_a/106_sp_fail_transfer.sql;
SOURCE db/10_group_a/107_ev_scheduled_payments.sql;
SOURCE db/10_group_a/108_sp_find_account.sql;
SOURCE db/10_group_a/109_sp_my_activity.sql;

-- 5. Group B procedures and supporting objects
SOURCE db/20_group_b/202_sp_history_balance_at.sql;
SOURCE db/20_group_b/203_create_reporting_tables.sql;
SOURCE db/20_group_b/204_v_account_balance.sql;
SOURCE db/20_group_b/205_sp_freeze_account.sql;
SOURCE db/20_group_b/206_sp_close_account.sql;
SOURCE db/20_group_b/207_sp_open_account.sql;
SOURCE db/20_group_b/208_sp_generate_statement.sql;
SOURCE db/20_group_b/209_sp_run_reconciliation.sql;
SOURCE db/20_group_b/210_workflow_requests.sql;
SOURCE db/20_group_b/211_qa_hardening.sql;
SOURCE db/20_group_b/212_customer_scheduled_payments.sql;

-- 6. Remote security roles; make private ignored copies of this installer
-- and the referenced security script, then replace both password
-- placeholders in the security-script copy before running the installer.
SOURCE db/20_group_b/299_security_roles_prod.sql;

-- 7. Synthetic demo data, loaded once after schema, routines, users,
-- grants, and seeded starting data exist. This calls settlement.
SOURCE sample_data/load_sample_data.sql;

-- =============================================================
-- Installation completed
-- =============================================================
