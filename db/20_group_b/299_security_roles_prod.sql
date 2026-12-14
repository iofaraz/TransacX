-- =====================================================================
-- 299_security_roles_prod.sql
-- Remote demo database counterpart to 299_security_roles.sql.
-- ---------------------------------------------------------------------
-- Replace both password placeholders in a private, ignored copy before
-- running this script. Do not execute this tracked template as-is.
--
-- Railway TCP Proxy does not provide a Render source-IP allowlist. The
-- '%' account host is therefore not a Render restriction: it can match
-- connections from any source that can reach the MySQL endpoint. Protect
-- these accounts with unique passwords, TLS, and the provider controls
-- available to the demo service.
--
-- Account roles and object grants below are otherwise kept consistent
-- with the local security script; no global privileges are granted.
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
-- Roles and remote logins
-- ---------------------------------------------------------------------
-- CREATE USER IF NOT EXISTS does not change an existing user's password.
-- For existing accounts, update the password separately with ALTER USER.
CREATE ROLE IF NOT EXISTS 'ledger_customer_role', 'ledger_admin_role';

CREATE USER IF NOT EXISTS 'ledger_customer'@'%' IDENTIFIED BY '__REPLACE_WITH_LEDGERCORE_DB_CUSTOMER_PASSWORD__';
CREATE USER IF NOT EXISTS 'ledger_admin'@'%'    IDENTIFIED BY '__REPLACE_WITH_LEDGERCORE_DB_ADMIN_PASSWORD__';

GRANT 'ledger_customer_role' TO 'ledger_customer'@'%';
GRANT 'ledger_admin_role'    TO 'ledger_admin'@'%';
SET DEFAULT ROLE ALL TO 'ledger_customer'@'%', 'ledger_admin'@'%';

-- Remove stale direct privileges without recreating users or credentials.
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'ledger_customer'@'%';
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'ledger_admin'@'%';
GRANT 'ledger_customer_role' TO 'ledger_customer'@'%';
GRANT 'ledger_admin_role'    TO 'ledger_admin'@'%';
SET DEFAULT ROLE ALL TO 'ledger_customer'@'%', 'ledger_admin'@'%';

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
-- by an older setup. These explicit revokes are necessary for least privilege.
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
