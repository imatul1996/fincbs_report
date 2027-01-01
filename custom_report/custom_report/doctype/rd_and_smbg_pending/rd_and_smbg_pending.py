# Copyright (c) 2026, atul and contributors
# For license information, please see license.txt

import time
import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate, now, nowdate
from custom_report.db_connection import get_dr_connection

_INSERT_COLUMNS = (
	"name", "creation", "modified", "modified_by", "owner", "docstatus",
	"date", "sol_id", "sol_desc", "cif_id", "schm_code", "schm_desc",
	"foracid", "acct_name", "acct_opn_date", "deposit_amount", "maturity_date",
	"deposit_period_mths", "deposit_period_days", "rm_id", "rm_name",
	"auth_id", "auth_role_id", "pending_instalments", "pending_amount",
	"total_instalment_paid",
)
_COL_LIST_MARIADB = ", ".join(f"`{c}`" for c in _INSERT_COLUMNS)
_COL_LIST_PG = ", ".join(f'"{c}"' for c in _INSERT_COLUMNS)
_ROW_PLACEHOLDER = "(" + ", ".join(["%s"] * len(_INSERT_COLUMNS)) + ")"
_RETRYABLE_TERMS = (
	"conflict with recovery", "canceling statement", "querycanceled",
	"serializationfailure", "55006", "40001",
	"connection", "timeout", "broken pipe", "server closed", "eof",
)


class RDandSMBGPending(Document):
	pass


def _build_rd_smbg_pending_query(ref_date_str: str) -> str:
	"""
	Optimized PostgreSQL query for RD & SMBG Pending:
	- Replaces crmuser.address JOIN with EXISTS semi-join (prevents row duplication & stops at first match)
	- Filters tbaadm.tdt to active RD/SMBG accounts via INNER JOIN main_data
	- Uses native COUNT(*) FILTER and removes unnecessary ORDER BY disk sort
	"""
	return f"""
WITH main_data AS (
    SELECT
        g.acid,
        g.sol_id,
        s.sol_desc,
        g.cif_id,
        g.schm_code,
        p.schm_desc,
        g.foracid,
        g.acct_name,
        g.acct_opn_date,
        t.maturity_date,
        t.last_repayment_date,
        d.rm_id,
        g2.emp_name AS rm_name,
        d2.auth_id,
        d2.auth_role_id,
        t.deposit_amount,
        t.deposit_period_mths,
        t.deposit_period_days
    FROM tbaadm.gam g
    INNER JOIN tbaadm.tam t ON g.acid = t.acid
    INNER JOIN tbaadm.gsp p ON g.schm_code = p.schm_code
    INNER JOIN tbaadm.sol s ON g.sol_id = s.sol_id
    LEFT JOIN custom.dsamap d ON g.foracid = d.account_number
    LEFT JOIN custom.dsaauth d2 ON d.rm_id = d2.user_id
    LEFT JOIN tbaadm.get g2 ON d2.user_id = g2.emp_id
    WHERE g.schm_code IN ('2005','2010','2011','2012','2013','2014','2015','2016')
      AND g.entity_cre_flg = 'Y'
      AND g.del_flg = 'N'
      AND g.acct_cls_flg = 'N'
      AND t.maturity_date >= DATE '{ref_date_str}'
      AND EXISTS (
          SELECT 1
          FROM crmuser.address a
          WHERE a.orgkey = g.cif_id
            AND a.preferredaddress = 'Y'
      )
),
tdt_summary AS (
    SELECT
        t.acid,
        COUNT(*) FILTER (WHERE t.flow_amt > 0) - COUNT(*) FILTER (WHERE t.tran_amt > 0) AS pending_instalments,
        SUM(t.flow_amt) - SUM(t.tran_amt) AS pending_amount,
        SUM(t.tran_amt) AS total_instalment_paid
    FROM tbaadm.tdt t
    INNER JOIN main_data m ON m.acid = t.acid
    WHERE t.flow_code = 'NI'
      AND (t.flow_amt > 0 OR t.tran_amt > 0)
      AND t.flow_date <= DATE '{ref_date_str}'
    GROUP BY t.acid
)
SELECT
    m.sol_id,
    m.sol_desc,
    m.cif_id,
    m.schm_code,
    m.schm_desc,
    m.foracid,
    m.acct_name,
    m.acct_opn_date,
    m.deposit_amount,
    m.maturity_date,
    m.deposit_period_mths,
    m.deposit_period_days,
    m.rm_id,
    m.rm_name,
    m.auth_id,
    m.auth_role_id,
    COALESCE(t.pending_instalments, 0) AS pending_instalments,
    COALESCE(t.pending_amount, 0) AS pending_amount,
    COALESCE(t.total_instalment_paid, 0) AS total_instalment_paid
FROM main_data m
LEFT JOIN tdt_summary t ON m.acid = t.acid
WHERE NOT (
    COALESCE(t.pending_instalments, 0) > 24
    AND m.last_repayment_date < (DATE '{ref_date_str}' - INTERVAL '1 year')
);
"""


def _build_insert_sql(n_rows: int, db_type: str) -> str:
	placeholders = ", ".join([_ROW_PLACEHOLDER] * n_rows)
	if db_type == "mariadb":
		return (
			f"INSERT IGNORE INTO `tabRD and SMBG Pending` ({_COL_LIST_MARIADB}) "
			f"VALUES {placeholders}"
		)
	return (
		f'INSERT INTO "tabRD and SMBG Pending" ({_COL_LIST_PG}) '
		f"VALUES {placeholders} ON CONFLICT DO NOTHING"
	)


def _format_batch_params(rows: list, ref_date_str: str, now_str: str, user: str) -> list:
	params = []
	extend = params.extend
	for row in rows:
		foracid = row[5] or ""
		name = f"{ref_date_str}_{foracid}" if foracid else frappe.generate_hash(length=10)
		extend((
			name,
			now_str,
			now_str,
			user,
			user,
			0,
			ref_date_str,
			row[0] or "",
			row[1] or "",
			row[2] or "",
			row[3] or "",
			row[4] or "",
			foracid,
			row[6] or "",
			row[7],
			flt(row[8] or 0.0),
			row[9],
			cint(row[10] or 0),
			cint(row[11] or 0),
			row[12] or "",
			row[13] or "",
			row[14] or "",
			row[15] or "",
			cint(row[16] or 0),
			flt(row[17] or 0.0),
			flt(row[18] or 0.0),
		))
	return params


def _stream_and_load_rd_smbg(query: str, ref_date_str: str, batch_size: int = 5000, max_retries: int = 5) -> int:
	"""
	Stream rows from DR PostgreSQL in batches and bulk-insert directly into MariaDB.
	Deletes existing rows for ref_date_str only after the first batch is fetched successfully.
	"""
	db_type = getattr(frappe.db, "db_type", "mariadb")
	now_str = now()
	user = frappe.session.user if getattr(frappe.session, "user", None) else "Administrator"
	full_sql = _build_insert_sql(batch_size, db_type)

	def _ensure_db() -> None:
		try:
			frappe.db.sql("SELECT 1")
		except Exception:
			try:
				frappe.db.close()
			except Exception:
				pass
			frappe.db.connect()

	def _exec(sql: str, params=None) -> None:
		cur = getattr(frappe.db, "_cursor", None)
		if cur is not None:
			cur.execute(sql) if params is None else cur.execute(sql, params)
		else:
			frappe.db.sql(sql) if params is None else frappe.db.sql(sql, params)

	for attempt in range(max_retries):
		conn = None
		deleted = False
		total_records = 0
		try:
			conn = get_dr_connection()
			with conn.cursor() as dr_cur:
				for tuning_sql in ("SET statement_timeout = 0;", "SET work_mem = '128MB';"):
					try:
						dr_cur.execute(tuning_sql)
					except Exception:
						pass
				dr_cur.execute(query)
				_ensure_db()

				if db_type == "mariadb":
					_exec("SET unique_checks = 0, foreign_key_checks = 0")
				try:
					while True:
						batch = dr_cur.fetchmany(batch_size)
						if not batch:
							break

						if not deleted:
							_exec("DELETE FROM `tabRD and SMBG Pending` WHERE `date` = %s", (ref_date_str,))
							deleted = True

						sql = full_sql if len(batch) == batch_size else _build_insert_sql(len(batch), db_type)
						_exec(sql, _format_batch_params(batch, ref_date_str, now_str, user))
						total_records += len(batch)

					if not deleted:
						_exec("DELETE FROM `tabRD and SMBG Pending` WHERE `date` = %s", (ref_date_str,))

					frappe.db.commit()
					return total_records
				finally:
					if db_type == "mariadb":
						try:
							_exec("SET unique_checks = 1, foreign_key_checks = 1")
						except Exception:
							pass
		except Exception as e:
			try:
				frappe.db.rollback()
			except Exception:
				pass
			_ensure_db()
			err_str = str(e).lower()
			is_retryable = any(term in err_str for term in _RETRYABLE_TERMS)
			if is_retryable and attempt < max_retries - 1:
				retry_delay = (attempt + 1) * 10
				frappe.log_error(
					message=f"RD & SMBG Pending Sync Retry (Attempt {attempt + 1}/{max_retries}). Retrying in {retry_delay}s... Error: {e}",
					title="RD & SMBG Pending Sync Retry",
				)
				time.sleep(retry_delay)
			else:
				frappe.log_error(message=frappe.get_traceback(), title="RD & SMBG Pending Sync Failed")
				raise
		finally:
			if conn:
				try:
					conn.close()
				except Exception:
					pass
	return 0


@frappe.whitelist()
def sync_rd_and_smbg_pending(sync_date=None, date=None):
	"""
	Superfast streaming sync for RD & SMBG Pending records from DR PostgreSQL to Frappe MariaDB.
	"""
	start_time = time.time()
	selected_date = sync_date or date
	if not selected_date:
		selected_date = add_days(getdate(nowdate()), -1)

	ref_date = getdate(selected_date)
	if ref_date >= getdate(nowdate()):
		frappe.throw(_("Today and future dates cannot be selected. Please select past dates only."))

	ref_date_str = str(ref_date)
	print(f"RD & SMBG Pending Sync - Starting sync for {ref_date_str}...", flush=True)

	query = _build_rd_smbg_pending_query(ref_date_str)
	total_records = _stream_and_load_rd_smbg(query, ref_date_str, batch_size=5000)

	try:
		frappe.cache.delete_keys("rd_smbg_pending:*")
		frappe.cache.delete_keys("sahayog_cache|*")
	except Exception:
		pass

	total_time = time.time() - start_time
	print(
		f"RD & SMBG Pending Sync - Synced and committed {total_records} records in {total_time:.2f}s.",
		flush=True,
	)
	frappe.logger("rd_smbg_sync").info(
		f"Synced {total_records} RD & SMBG Pending records for {ref_date_str} in {total_time:.2f}s."
	)

	return _("Successfully synced {0} RD and SMBG Pending records for date {1} in {2:.2f} seconds.").format(
		total_records, ref_date_str, total_time
	)


def daily_sync_rd_and_smbg_pending(sync_date=None):
	"""
	Cron job triggered daily for automated T-1 synchronization.
	"""
	if sync_date is None:
		sync_enabled = cint(frappe.db.get_single_value("Drishti Settings", "auto_sync"))
		if not sync_enabled:
			frappe.logger("scheduler").info("Daily RD & SMBG Pending Sync: Sync is disabled in Drishti Settings. Skipping.")
			return

		sync_date = add_days(getdate(nowdate()), -1)
		frappe.logger("scheduler").info(f"Daily RD & SMBG Pending Sync: Starting sync for {sync_date}.")
		try:
			msg = sync_rd_and_smbg_pending(sync_date=sync_date)
			frappe.logger("scheduler").info(f"Daily RD & SMBG Pending Sync: {msg}")
		except Exception as e:
			frappe.log_error(f"Daily RD & SMBG Pending Sync Error for {sync_date}: {e}", "RD & SMBG Pending Sync Error")
		return

	return sync_rd_and_smbg_pending(sync_date=str(sync_date))
