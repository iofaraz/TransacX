-- =====================================================================
-- 299_security_roles.sql                    Owner: B1   UC18 (Phase 3)
-- ---------------------------------------------------------------------
-- Role-based access. MySQL has no row-level security, so we do it in
-- three layers:
--
--   1. Two MySQL roles
--        ledger_customer_role : may only CALL customer procedures and
--                               SELECT from the v_my_ views, plus the
--                               two public lists BANK and ACCOUNT_TYPE.
--                               No other tables.
--        ledger_admin_role    : may CALL every procedure and SELECT
--                               normal banking tables/views, but not
--                               password hashes or application sessions.
--   2. Two MySQL logins the app (or Workbench) connects with
--        ledger_customer  /  Customer#2026
--        ledger_admin     /  Admin#2026
--   3. Views and procedures filter rows by who logged in with
--      sp_log_in (fn_current_customer, fn_can_see_account in 201).
--
-- Procedures run with the rights of the person who CREATED them
-- (SQL SECURITY DEFINER, the MySQL default), so a customer can change
-- data only through our procedures, which check every rule.
--
-- Numbered 299 so it always runs LAST (after every 1xx and 2xx file).
-- It only grants procedures that exist, so it works even if some are
-- not written yet. Re-run it after adding new procedures.
--
-- Cash (sp_deposit, sp_withdraw) is handled by staff at the cash desk,
-- so customers do NOT get those; admins have EXECUTE on everything.
-- =====================================================================
USE ledgercore;

-- ---------------------------------------------------------------------
-- Views a customer may read: only their own rows (admin sees all)
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_my_accounts AS
SELECT a.account_id, a.account_number, b.bank_name, t.type_name,
       a.balance, a.status, a.opened_at
FROM ACCOUNT a
JOIN BANK b         ON b.bank_id = a.bank_id
JOIN ACCOUNT_TYPE t ON t.account_type_id = a.account_type_id
WHERE a.account_kind = 'CUSTOMER'
  AND (a.customer_id = fn_current_customer() OR (fn_current_role() <=> 'ADMIN'));

CREATE OR REPLACE VIEW v_my_ledger AS
SELECT l.entry_id, l.posted_at, a.account_number, l.txn_id, tx.txn_type,
       tx.status, l.direction,
       IF(l.direction = 'C', l.amount, -l.amount) AS amount
FROM LEDGER_ENTRY l
JOIN ACCOUNT a       ON a.account_id = l.account_id
JOIN TRANSACTIONS tx ON tx.txn_id = l.txn_id
WHERE a.account_kind = 'CUSTOMER'
  AND (a.customer_id = fn_current_customer() OR (fn_current_role() <=> 'ADMIN'));

-- ---------------------------------------------------------------------
-- Roles and logins
-- ---------------------------------------------------------------------
-- This migration does not drop or recreate users or roles. It preserves
-- existing credentials and assignments. CREATE ... IF NOT EXISTS makes
-- first-time setup convenient without changing an existing account.
CREATE ROLE IF NOT EXISTS 'ledger_customer_role', 'ledger_admin_role';

CREATE USER IF NOT EXISTS 'ledger_customer'@'localhost' IDENTIFIED BY 'Customer#2026';
CREATE USER IF NOT EXISTS 'ledger_admin'@'localhost'    IDENTIFIED BY 'Admin#2026';

GRANT 'ledger_customer_role' TO 'ledger_customer'@'localhost';
GRANT 'ledger_admin_role'    TO 'ledger_admin'@'localhost';
SET DEFAULT ROLE ALL TO 'ledger_customer'@'localhost', 'ledger_admin'@'localhost';

-- Remove stale direct privileges without recreating users or credentials.
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'ledger_customer'@'localhost';
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'ledger_admin'@'localhost';
GRANT 'ledger_customer_role' TO 'ledger_customer'@'localhost';
GRANT 'ledger_admin_role'    TO 'ledger_admin'@'localhost';
SET DEFAULT ROLE ALL TO 'ledger_customer'@'localhost', 'ledger_admin'@'localhost';

-- Missing grants are expected on a new install. Ignore only the MySQL
-- errors raised when a matching privilege does not exist.
DROP PROCEDURE IF EXISTS tmp_revoke_role_schema;
DELIMITER $$
CREATE PROCEDURE tmp_revoke_role_schema()
BEGIN
    DECLARE CONTINUE HANDLER FOR 1141, 1147, 1403 BEGIN END;

    REVOKE ALL PRIVILEGES ON ledgercore.* FROM 'ledger_customer_role';
    REVOKE ALL PRIVILEGES ON ledgercore.* FROM 'ledger_admin_role';
    REVOKE ALL PRIVILEGES ON ledgercore.CUSTOMER FROM 'ledger_admin_role';
    REVOKE ALL PRIVILEGES ON ledgercore.APP_SESSION FROM 'ledger_admin_role';
END$$
DELIMITER ;
CALL tmp_revoke_role_schema();
DROP PROCEDURE tmp_revoke_role_schema;

-- Remove stale object-level privileges held by the customer role before
-- adding the new allowlist. Individual object grants are not covered by a
-- schema-level revoke.
DROP PROCEDURE IF EXISTS tmp_revoke_customer_objects;
DELIMITER $$
CREATE PROCEDURE tmp_revoke_customer_objects()
BEGIN
    DECLARE v_name VARCHAR(64);
    DECLARE v_done BOOLEAN DEFAULT FALSE;
    DECLARE c CURSOR FOR
        SELECT TABLE_NAME
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = 'ledgercore';
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

    OPEN c;
    revoke_loop: LOOP
        FETCH c INTO v_name;
        IF v_done THEN LEAVE revoke_loop; END IF;
        SET @sql = CONCAT('REVOKE ALL PRIVILEGES ON ledgercore.', v_name,
                          ' FROM ''ledger_customer_role''');
        BEGIN
            DECLARE CONTINUE HANDLER FOR 1141, 1147, 1403 BEGIN END;
            PREPARE s FROM @sql;
            EXECUTE s;
            DEALLOCATE PREPARE s;
        END;
    END LOOP;
    CLOSE c;
END$$
DELIMITER ;
CALL tmp_revoke_customer_objects();
DROP PROCEDURE tmp_revoke_customer_objects;

-- Admin normal banking data and routines. Password/session/authentication
-- data is deliberately excluded. Existing objects are granted conditionally.
DROP PROCEDURE IF EXISTS tmp_grant_admin_objects;
DELIMITER $$
CREATE PROCEDURE tmp_grant_admin_objects()
BEGIN
    DECLARE v_name VARCHAR(64);
    DECLARE v_done BOOLEAN DEFAULT FALSE;
    DECLARE c CURSOR FOR
        SELECT TABLE_NAME
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = 'ledgercore'
          AND TABLE_NAME IN (
              'BANK','ACCOUNT_TYPE','ACCOUNT','CUSTOMER','TRANSACTIONS',
              'LEDGER_ENTRY','INTERBANK_TRANSFER','SCHEDULED_PAYMENT',
              'STATEMENT','STATEMENT_LINE','RECON_RUN','RECON_DISCREPANCY',
              'ACCOUNT_REQUEST','v_account_balance','v_my_accounts',
              'v_my_ledger','v_my_account_requests','v_my_scheduled_payments'
          );
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

    OPEN c;
    grant_loop: LOOP
        FETCH c INTO v_name;
        IF v_done THEN LEAVE grant_loop; END IF;
        IF v_name = 'CUSTOMER' THEN
            SET @sql = CONCAT(
                'GRANT SELECT (customer_id, full_name, email, phone, role, created_at) ',
                'ON ledgercore.CUSTOMER TO ''ledger_admin_role''');
        ELSE
            SET @sql = CONCAT('GRANT SELECT ON ledgercore.', v_name,
                              ' TO ''ledger_admin_role''');
        END IF;
        PREPARE s FROM @sql;
        EXECUTE s;
        DEALLOCATE PREPARE s;
    END LOOP;
    CLOSE c;
END$$
DELIMITER ;
CALL tmp_grant_admin_objects();
DROP PROCEDURE tmp_grant_admin_objects;
GRANT EXECUTE ON ledgercore.* TO 'ledger_admin_role';

-- Existing customer views/tables are granted only when present.
DROP PROCEDURE IF EXISTS tmp_grant_customer_objects;
DELIMITER $$
CREATE PROCEDURE tmp_grant_customer_objects()
BEGIN
    DECLARE v_name VARCHAR(64);
    DECLARE v_done BOOLEAN DEFAULT FALSE;
    DECLARE c CURSOR FOR
        SELECT TABLE_NAME
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = 'ledgercore'
          AND TABLE_NAME IN (
              'v_my_accounts','v_my_ledger','v_my_account_requests',
              'v_my_scheduled_payments','BANK','ACCOUNT_TYPE'
          );
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

    OPEN c;
    grant_loop: LOOP
        FETCH c INTO v_name;
        IF v_done THEN LEAVE grant_loop; END IF;
        SET @sql = CONCAT('GRANT SELECT ON ledgercore.', v_name,
                          ' TO ''ledger_customer_role''');
        PREPARE s FROM @sql;
        EXECUTE s;
        DEALLOCATE PREPARE s;
    END LOOP;
    CLOSE c;
END$$
DELIMITER ;
CALL tmp_grant_customer_objects();
DROP PROCEDURE tmp_grant_customer_objects;

-- Remove direct administrative/financial privileges if they were granted
-- by an older setup. This migration is additive and does not recreate
-- the users or roles, but these explicit revokes are necessary for least
-- privilege.
DROP PROCEDURE IF EXISTS tmp_revoke_customer_admin_procs;
DELIMITER $$
CREATE PROCEDURE tmp_revoke_customer_admin_procs()
BEGIN
    DECLARE v_name VARCHAR(64);
    DECLARE v_done BOOLEAN DEFAULT FALSE;
    DECLARE c CURSOR FOR
        SELECT ROUTINE_NAME
        FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = 'ledgercore'
          AND ROUTINE_TYPE = 'PROCEDURE'
          AND ROUTINE_NAME IN (
              'sp_post_entries','sp_deposit','sp_withdraw','sp_close_account',
              'sp_review_account_request','sp_run_settlement','sp_fail_transfer',
              'sp_run_reconciliation','sp_run_scheduled_payments'
          );
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

    OPEN c;
    revoke_loop: LOOP
        FETCH c INTO v_name;
        IF v_done THEN LEAVE revoke_loop; END IF;
        SET @sql = CONCAT('REVOKE EXECUTE ON PROCEDURE ledgercore.', v_name,
                          ' FROM ''ledger_customer_role''');
        BEGIN
            DECLARE CONTINUE HANDLER FOR 1141, 1147, 1403 BEGIN END;
            PREPARE s FROM @sql;
            EXECUTE s;
            DEALLOCATE PREPARE s;
        END;
    END LOOP;
    CLOSE c;
END$$
DELIMITER ;

CALL tmp_revoke_customer_admin_procs();
DROP PROCEDURE tmp_revoke_customer_admin_procs;

-- Customer: only these procedures (granted one by one, if they exist)
DROP PROCEDURE IF EXISTS tmp_grant_customer_procs;
DELIMITER $$
CREATE PROCEDURE tmp_grant_customer_procs()
BEGIN
    DECLARE v_name VARCHAR(64);
    DECLARE v_done BOOLEAN DEFAULT FALSE;
    DECLARE c CURSOR FOR
        SELECT ROUTINE_NAME
        FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = 'ledgercore'
          AND ROUTINE_TYPE   = 'PROCEDURE'
          AND ROUTINE_NAME IN ('sp_sign_up', 'sp_log_in', 'sp_log_out',
                               'sp_open_account',
                               'sp_transfer_intra', 'sp_transfer_inter',
                               'sp_account_history', 'sp_balance_at',
                               'sp_generate_statement',
                               'sp_find_account', 'sp_my_activity',
                               'sp_mark_activity_seen',
                               'sp_freeze_account',
                               'sp_submit_deposit_request',
                               'sp_submit_withdrawal_request',
                               'sp_request_account_closure',
                               'sp_request_account_unfreeze',
                               'sp_cancel_account_request',
                               'sp_schedule_payment',
                               'sp_set_scheduled_payment_active');
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

    OPEN c;
    grant_loop: LOOP
        FETCH c INTO v_name;
        IF v_done THEN LEAVE grant_loop; END IF;
        SET @sql = CONCAT('GRANT EXECUTE ON PROCEDURE ledgercore.', v_name,
                          ' TO ''ledger_customer_role''');
        PREPARE s FROM @sql;
        EXECUTE s;
        DEALLOCATE PREPARE s;
    END LOOP;
    CLOSE c;
END$$
DELIMITER ;

CALL tmp_grant_customer_procs();
DROP PROCEDURE tmp_grant_customer_procs;

-- What each role can do now
SHOW GRANTS FOR 'ledger_customer_role';
SHOW GRANTS FOR 'ledger_admin_role';
