# UI ↔ backend dependencies

Both front ends — the React web app (`web/` through `api/`) and the Streamlit app (`app/`) — use only the stored procedures, views and tables that exist in this repository. This document lists where the Figma designs go beyond what the backend supports today, and backend issues found while testing. Fixing these belongs to the database/workflow work, not the UI.

## Backend issues found during testing

1. **Fixed: `299_security_roles.sql` now tolerates missing grants.** Its `REVOKE` statements target privileges that do not exist yet on a brand-new MySQL server. The script now handles errors 1141, 1147 and 1403 around the schema, per-object and procedure revokes, so existing grants are removed while absent grants do not stop setup. The per-loop handlers are scoped to the revoke statements so cursor end-of-data handling remains unchanged.
2. **The previous UI's "My submitted requests" list failed for customers** with error 1370. It called `fn_current_customer()` from the app, and the customer role has no `EXECUTE` on functions. The new UI reads `v_my_account_requests` without that filter; the view already filters by the logged-in customer. This was an app bug, now fixed in the app. No backend change is needed.

3. **Fixed in the QA pass (see `QA_TEST_REPORT.md`):** receiver status check in `sp_transfer_inter` (DB-01); amount cap of PKR 1,000,000,000 in `sp_post_entries`, `sp_transfer_inter` and both submit-request procedures (DB-02); statement reuse in `sp_generate_statement` (DB-05); explicit limit clamp in `sp_my_activity` (DB-06); page ≥ 1 in `sp_account_history` (DB-07); `LOGIN_ATTEMPT` table with lockout in `sp_log_in` (SEC-01); stretched hashing with upgrade on login (SEC-02); name rule in `sp_sign_up` (SEC-05); `sp_dev_login_as` moved to `db/90_dev` (SEC-06); hourly `ev_cleanup_sessions` and date-range indexes (`211_qa_hardening.sql`). No procedure parameter list changed.

## React web app: endpoint → database map

The API (`api/main.py`) holds one MySQL connection per signed-in browser, opened with the customer login and re-opened with the admin login for admins, exactly like the Streamlit app. It adds no business rules of its own beyond input checks (amount format, 16-digit numbers, dates) and rate limits; the procedures decide.

| Endpoint | Database object |
|---|---|
| `POST /api/auth/login`, `/register`, `/logout` | `sp_log_in`, `sp_sign_up`, `sp_log_out` |
| `GET /api/banks`, `/account-types` | `BANK`, `ACCOUNT_TYPE` (customer grant) |
| `GET /api/lookup/{number}` | `sp_find_account` (30 per minute per session, QA SEC-04) |
| `GET/POST /api/me/accounts` | `v_my_accounts`, `sp_open_account` |
| `GET /api/me/activity`, `POST …/seen` | `sp_my_activity`, `sp_mark_activity_seen` |
| `GET /api/me/accounts/{id}/history`, `…/balance` | `sp_account_history`, `sp_balance_at` |
| `POST /api/me/transfers` | `sp_transfer_intra` when `sp_find_account` returns the sender's bank, else `sp_transfer_inter` |
| `GET/POST/DELETE /api/me/requests…` | `v_my_account_requests`, `sp_submit_deposit_request`, `sp_submit_withdrawal_request`, `sp_cancel_account_request` |
| `POST /api/me/accounts/{id}/freeze`, `…/unfreeze-request`, `…/closure-request` | `sp_freeze_account`, `sp_request_account_unfreeze`, `sp_request_account_closure` |
| `POST /api/me/accounts/{id}/statement` | `sp_generate_statement` |
| `GET /api/admin/overview`, `customers`, `accounts`, `transactions`, `reports`, `activity`, `settings` | read-only SELECTs under the admin grant (copied from `app/services/admin.py`, settlement legs excluded from volumes) |
| `POST /api/admin/accounts/{id}/freeze`, `…/close` | `sp_freeze_account`, `sp_close_account` |
| `GET /api/admin/requests`, `POST …/{id}/review` | `ACCOUNT_REQUEST`, `sp_review_account_request` |
| `POST /api/admin/cash/{deposit,withdraw}` | `sp_deposit`, `sp_withdraw` |
| `GET/POST /api/admin/settlement…`, `POST /api/admin/transfers/{id}/fail` | `sp_run_settlement`, `sp_fail_transfer` |
| `GET/POST /api/admin/recon…` | `RECON_RUN`, `RECON_DISCREPANCY`, `sp_run_reconciliation` |
| `GET/POST /api/admin/scheduled…` | `SCHEDULED_PAYMENT`, `sp_run_scheduled_payments` |

## Designed features that need backend support

| Designed feature | Status in the UI | Missing backend piece |
|---|---|---|
| Audit / activity log | Shows activity derived from existing records, with a banner saying so | An append-only `AUDIT_LOG` (or login-history) table written by procedures. Logins, failed sign-ins and admin views are not recorded today. |
| Admin unfreeze button | Explained in the UI: unfreezing happens by approving the customer's unfreeze request | An admin `sp_unfreeze_account` if a direct unfreeze is wanted |
| Editing customer profiles (admin) | Customers page is read-only | Procedures to update name, phone or email |
| Settings: edit banks, account types, daily limits | Read-only reference data | Procedures to manage `BANK` / `ACCOUNT_TYPE` |
| Statement history (list of past statements) for customers | Customers can generate statements and download or print them | A `v_my_statements` view (customers cannot read `STATEMENT`). Every generation already persists a statement. |
| Full transaction history beyond 200 lines on the customer Transactions page | The page shows the latest 200 lines (the cap in `sp_my_activity`); per-account date-range history is on Account details | A paged activity procedure |
| Customer scheduled payments (`/scheduled`) | Customers create, list, pause and resume standing payments (same bank only) via `GET/POST /api/me/scheduled`, `POST /api/me/scheduled/{id}/pause\|resume` | `db/20_group_b/212_customer_scheduled_payments.sql` (view + 2 procedures), then re-run `299_security_roles*.sql`. Editing amount/frequency is not offered; pause and create a new one |
| Password reset / change password | Not shown | Procedures for password change and reset |
| Recipient name before an inter-bank transfer | Shown as a masked name from `sp_find_account` | Nothing missing |
| Settlement scoped to selected transfers | Not offered; the UI warns that settlement is global | A scoped settlement procedure, if wanted |

No screen simulates success for a missing feature, writes to tables directly, or calls a procedure that does not exist.
