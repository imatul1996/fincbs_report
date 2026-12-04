import frappe
import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal


def _has_access():
	user = frappe.session.user
	if not user or user == "Guest":
		return False
	if user == "Administrator":
		return True
	roles = frappe.get_roles(user)
	return "Double Transaction Utility Tool" in roles


def get_context(context):
	if not _has_access():
		context.show_form = False
	else:
		context.show_form = True
	context.is_admin = frappe.session.user == "Administrator"
	return context


@frappe.whitelist(allow_guest=True)
def check_db_connectivity():
	"""Check DR database connectivity status."""
	if not _has_access():
		frappe.throw("Access Denied", frappe.PermissionError)
	from custom_report.db_connection import get_dr_connection
	import time

	try:
		start = time.time()
		conn = get_dr_connection()
		elapsed = round((time.time() - start) * 1000)
		with conn.cursor() as cur:
			cur.execute("SELECT version()")
			db_version = cur.fetchone()[0]
			cur.execute("SELECT NOW()")
			db_time = cur.fetchone()[0]
		conn.close()
		return {
			"status": "connected",
			"message": "DR Database connected successfully",
			"latency_ms": elapsed,
			"db_version": db_version,
			"db_time": str(db_time),
		}
	except Exception as e:
		return {
			"status": "failed",
			"message": str(e),
		}


def _build_csv(rows, columns=None, include_header=True):
	buf = io.StringIO()
	writer = csv.writer(buf, lineterminator="\r\n")

	if include_header and columns:
		writer.writerow(columns)

	date_only_cols = {"lchg_time", "rcre_time", "entry_date", "pstd_date", "vfd_date"}

	for row in rows:
		cleaned = []
		for idx, val in enumerate(row):
			col = (columns[idx] if columns and idx < len(columns) else "") or ""
			col_key = str(col).strip().lower()
			if val is None:
				cleaned.append("")
			elif isinstance(val, Decimal):
				cleaned.append(format(val, "f"))
			elif isinstance(val, datetime):
				if val.time() == datetime.min.time() or col_key in date_only_cols or col_key.endswith("_date"):
					cleaned.append(val.date().strftime("%d-%m-%Y"))
				else:
					cleaned.append(val.isoformat())
			elif isinstance(val, date):
				cleaned.append(val.strftime("%d-%m-%Y"))
			else:
				cleaned.append(str(val))
		writer.writerow(cleaned)

	csv_content = buf.getvalue()
	buf.close()
	return csv_content


@frappe.whitelist(allow_guest=True)
def download_transactions():
	"""API endpoint for batch CSV download of transactions."""
	if not _has_access():
		frappe.throw("Access Denied", frappe.PermissionError)
	from custom_report.db_connection import execute_dr_query

	account_value = (frappe.form_dict.get("account_value") or "").strip()
	start_date = frappe.form_dict.get("start_date")
	end_date = frappe.form_dict.get("end_date")
	offset = int(frappe.form_dict.get("offset", 0))
	limit = int(frappe.form_dict.get("limit", 50000))

	if not account_value:
		frappe.throw("Enter the account value.")
	if not start_date or not end_date:
		frappe.throw("Select start and end dates.")

	base_join = """
		FROM tbaadm.gam g
		INNER JOIN tbaadm.htd h
		    ON g.acid = h.acid
		   AND h.pstd_flg = 'Y'
		INNER JOIN (
		    SELECT DISTINCT
		        h2.tran_id,
		        h2.tran_date
		    FROM tbaadm.htd h2
		    INNER JOIN tbaadm.gam g2
		        ON h2.acid = g2.acid
		       AND h2.pstd_flg = 'Y'
		    WHERE (
		            g2.bacid = %(account_value)s
		         OR g2.foracid = %(account_value)s
		         OR g2.gl_sub_head_code = %(account_value)s
		         OR g2.schm_code = %(account_value)s
		          )
		      AND h2.tran_date BETWEEN %(start_date)s AND %(end_date)s
		) v
		    ON h.tran_id = v.tran_id
		   AND h.tran_date = v.tran_date
	"""

	params = {
		"account_value": account_value,
		"start_date": start_date,
		"end_date": end_date,
		"limit": limit,
		"offset": offset,
	}

	try:
		count_rows = execute_dr_query("SELECT COUNT(*) " + base_join, params)
		total = count_rows[0][0] if count_rows else 0
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Transaction Count Error")
		err = str(e)
		if "connect" in err.lower() or "timeout" in err.lower() or "connection" in err.lower():
			frappe.throw("Unable to connect to DR Database. Check VPN/network and try again.")
		frappe.throw("The report could not be generated. Try again in a moment.")

	if total == 0:
		frappe.throw("No posted transactions found for this account and date range.")

	data_sql = f"""
		SELECT
		    g.cif_id,
		    g.foracid,
		    g.bacid,
		    g.acct_name,
		    g.acct_opn_date,
		    g.acct_cls_date,
		    g.sol_id,
		    g.schm_code,
		    g.schm_type,
		    g.gl_sub_head_code,
		    g.clr_bal_amt,
		    h.*
		{base_join}
		ORDER BY
		    h.tran_date,
		    h.tran_id
		LIMIT %(limit)s OFFSET %(offset)s
	"""
	try:
		columns, rows = execute_dr_query(data_sql, params, return_columns=True)
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Transaction Data Error")
		err = str(e)
		if "connect" in err.lower() or "timeout" in err.lower() or "connection" in err.lower():
			frappe.throw("Unable to connect to DR Database. Check VPN/network and try again.")
		frappe.throw("The report could not be generated. Try again in a moment.")

	csv_content = _build_csv(rows, columns=columns, include_header=(offset == 0))

	frappe.local.response["message"] = {
		"total": total,
		"batch_rows": len(rows),
		"csv": csv_content,
	}
