-- =====================================================================
-- 212_customer_scheduled_payments.sql      Customer scheduled payments
-- ---------------------------------------------------------------------
-- Lets a customer create, list, pause and resume their own standing
-- payments. NO table or column changes: it uses the existing
-- SCHEDULED_PAYMENT table, and the existing sp_run_scheduled_payments
-- (107) keeps being the only thing that moves the money.
--
--   v_my_scheduled_payments            the caller's own standing payments
--   sp_schedule_payment(from_id, to_id, amount, frequency, start_date)
--   sp_set_scheduled_payment_active(schedule_id, active)
--                                       pause (0) / resume (1)
--
-- Rules mirror what sp_run_scheduled_payments enforces when it runs, so a
-- schedule that is accepted here is one the runner can actually pay:
--   * both accounts are CUSTOMER accounts in the SAME bank
--   * the sender account is the caller's own and ACTIVE
--   * the receiver account is ACTIVE
--
-- Safe to re-run. Re-run 299_security_roles.sql afterwards so the
-- customer role is granted the new view and procedures.
-- =====================================================================
USE ledgercore;

CREATE OR REPLACE VIEW v_my_scheduled_payments AS
SELECT s.schedule_id, s.from_account_id, fa.account_number AS from_account,
       s.to_account_id, ta.account_number AS to_account, tb.bank_code AS to_bank_code,
       CONCAT(SUBSTRING_INDEX(TRIM(tc.full_name), ' ', 1),
              IF(LOCATE(' ', TRIM(tc.full_name)) > 0,
                 CONCAT(' ', LEFT(SUBSTRING_INDEX(TRIM(tc.full_name), ' ', -1), 1), '.'),
                 '')) AS payee_name,
       s.amount, s.frequency, s.next_run_at, s.is_active
FROM SCHEDULED_PAYMENT s
JOIN ACCOUNT fa ON fa.account_id = s.from_account_id
JOIN ACCOUNT ta ON ta.account_id = s.to_account_id
JOIN BANK tb    ON tb.bank_id = ta.bank_id
JOIN CUSTOMER tc ON tc.customer_id = ta.customer_id
WHERE fa.account_kind = 'CUSTOMER'
  AND (fa.customer_id = fn_current_customer() OR (fn_current_role() <=> 'ADMIN'));

DROP PROCEDURE IF EXISTS sp_schedule_payment;
DROP PROCEDURE IF EXISTS sp_set_scheduled_payment_active;

DELIMITER $$

CREATE PROCEDURE sp_schedule_payment(
    IN p_from_id    INT,
    IN p_to_id      INT,
    IN p_amount     DECIMAL(18,2),
    IN p_frequency  VARCHAR(10),
    IN p_start_date DATE
)
BEGIN
    DECLARE v_msg         VARCHAR(128);
    DECLARE v_freq        VARCHAR(10);
    DECLARE v_from_bank   INT         DEFAULT NULL;
    DECLARE v_from_kind   VARCHAR(10);
    DECLARE v_from_status VARCHAR(10);
    DECLARE v_to_bank     INT         DEFAULT NULL;
    DECLARE v_to_kind     VARCHAR(10);
    DECLARE v_to_status   VARCHAR(10);
    DECLARE v_new_id      INT;

    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    IF NOT (fn_current_role() <=> 'CUSTOMER') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Only customers can schedule payments';
    END IF;
    IF p_from_id IS NULL OR NOT COALESCE(fn_can_see_account(p_from_id), FALSE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'You can only use your own accounts';
    END IF;
    IF p_amount IS NULL OR p_amount <= 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Amount must be more than 0';
    END IF;
    IF p_amount > 1000000000 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Amount is too large: the most per transaction is PKR 1,000,000,000.00';
    END IF;
    SET v_freq = UPPER(TRIM(p_frequency));
    IF v_freq IS NULL OR v_freq NOT IN ('DAILY', 'WEEKLY', 'MONTHLY') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Frequency must be daily, weekly or monthly';
    END IF;
    IF p_to_id IS NULL OR p_from_id = p_to_id THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'From and to must be two different accounts';
    END IF;
    IF p_start_date IS NULL OR p_start_date < CURDATE() THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The first payment date cannot be in the past';
    END IF;
    IF p_start_date > DATE_ADD(CURDATE(), INTERVAL 5 YEAR) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The first payment date is too far ahead';
    END IF;

    START TRANSACTION;

    -- Lock the sender row: serialises two quick submits from the same
    -- account, so the duplicate check below cannot be raced past.
    SELECT bank_id, account_kind, status
      INTO v_from_bank, v_from_kind, v_from_status
    FROM ACCOUNT WHERE account_id = p_from_id FOR UPDATE;

    SELECT bank_id, account_kind, status
      INTO v_to_bank, v_to_kind, v_to_status
    FROM ACCOUNT WHERE account_id = p_to_id;

    IF v_from_bank IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Sender account does not exist';
    END IF;
    IF v_to_bank IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Receiver account does not exist';
    END IF;
    IF v_from_kind <> 'CUSTOMER' OR v_to_kind <> 'CUSTOMER' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Scheduled payments are only allowed between customer accounts';
    END IF;
    IF v_from_bank <> v_to_bank THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Scheduled payments can only go to accounts in the same bank';
    END IF;
    IF v_from_status <> 'ACTIVE' THEN
        SET v_msg = CONCAT('Sender account is ', v_from_status);
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg;
    END IF;
    IF v_to_status <> 'ACTIVE' THEN
        SET v_msg = CONCAT('Receiver account is ', v_to_status);
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg;
    END IF;

    IF EXISTS (
        SELECT 1 FROM SCHEDULED_PAYMENT
        WHERE from_account_id = p_from_id AND to_account_id = p_to_id
          AND amount = p_amount AND frequency = v_freq AND is_active = TRUE
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'You already have an identical active scheduled payment';
    END IF;

    INSERT INTO SCHEDULED_PAYMENT
        (from_account_id, to_account_id, amount, frequency, next_run_at, is_active)
    VALUES
        (p_from_id, p_to_id, p_amount, v_freq, CAST(p_start_date AS DATETIME), TRUE);
    SET v_new_id = LAST_INSERT_ID();

    COMMIT;

    SELECT v_new_id AS schedule_id, v_freq AS frequency,
           CAST(p_start_date AS DATETIME) AS next_run_at;
END$$

CREATE PROCEDURE sp_set_scheduled_payment_active(
    IN p_schedule_id INT,
    IN p_active      BOOLEAN
)
BEGIN
    DECLARE v_from   INT         DEFAULT NULL;
    DECLARE v_freq   VARCHAR(10);
    DECLARE v_next   DATETIME;
    DECLARE v_is_on  BOOLEAN;

    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    IF NOT (fn_current_role() <=> 'CUSTOMER') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Only customers can change scheduled payments';
    END IF;
    IF p_schedule_id IS NULL OR p_active IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Scheduled payment and state are required';
    END IF;

    START TRANSACTION;

    SELECT from_account_id, frequency, next_run_at, is_active
      INTO v_from, v_freq, v_next, v_is_on
    FROM SCHEDULED_PAYMENT WHERE schedule_id = p_schedule_id FOR UPDATE;

    -- Same message for "missing" and "not yours": do not reveal other ids.
    IF v_from IS NULL OR NOT COALESCE(fn_can_see_account(v_from), FALSE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'No such scheduled payment on your accounts';
    END IF;

    IF p_active AND NOT v_is_on THEN
        -- Resuming: skip the dates missed while paused, so the runner does
        -- not charge a backlog of old payments one day at a time.
        WHILE v_next < CURDATE() DO
            SET v_next = CASE v_freq
                             WHEN 'DAILY'   THEN DATE_ADD(v_next, INTERVAL 1 DAY)
                             WHEN 'WEEKLY'  THEN DATE_ADD(v_next, INTERVAL 1 WEEK)
                             ELSE                DATE_ADD(v_next, INTERVAL 1 MONTH)
                         END;
        END WHILE;
        UPDATE SCHEDULED_PAYMENT SET is_active = TRUE, next_run_at = v_next
        WHERE schedule_id = p_schedule_id;
    ELSEIF NOT p_active AND v_is_on THEN
        UPDATE SCHEDULED_PAYMENT SET is_active = FALSE
        WHERE schedule_id = p_schedule_id;
    END IF;

    COMMIT;

    SELECT p_schedule_id AS schedule_id, p_active AS is_active;
END$$

DELIMITER ;
