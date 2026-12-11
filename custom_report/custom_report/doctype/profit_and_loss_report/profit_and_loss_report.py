# Copyright (c) 2026, atul and contributors
# For license information, please see license.txt

from collections import defaultdict

import frappe
import psycopg2.extras
from frappe.utils import flt
from frappe.model.document import Document

from custom_report.db_connection import get_dr_connection

TRIAL_BALANCE_QUERY = """
SELECT
	'OFFICE' AS acct_category,
	g.schm_type,
	g.schm_code,
	g.sol_id,
	g.gl_sub_head_code,
	g.bacid,
	g.acct_name,
	SUM(g.clr_bal_amt) AS clr_bal_amt,
	SUM(e.tran_date_bal) AS balance,
	g2.schm_desc,
	g.acct_cls_flg,
	g.del_flg
FROM
	tbaadm.gam g
JOIN
	tbaadm.gsp g2
		ON g.schm_code = g2.schm_code
		AND g.acct_ownership = 'O'
LEFT JOIN
	tbaadm.eab e
		ON e.acid = g.acid
		AND %(sync_date)s::DATE BETWEEN e.eod_date AND e.end_eod_date
GROUP BY
	g.schm_type,
	g.schm_code,
	g.sol_id,
	g.gl_sub_head_code,
	g.bacid,
	g.acct_name,
	g2.schm_desc,
	g.del_flg,
	g.acct_cls_flg
HAVING
	COALESCE(SUM(g.clr_bal_amt), 0) <> 0
	OR COALESCE(SUM(e.tran_date_bal), 0) <> 0
UNION ALL
SELECT
	'CUSTOMER' AS acct_category,
	g.schm_type,
	g.schm_code,
	g.sol_id,
	g.gl_sub_head_code,
	g.bacid,
	NULL AS acct_name,
	SUM(g.clr_bal_amt) AS clr_bal_amt,
	SUM(e.tran_date_bal) AS balance,
	g2.schm_desc,
	g.acct_cls_flg,
	g.del_flg
FROM
	tbaadm.gam g
JOIN
	tbaadm.gsp g2
		ON g.schm_code = g2.schm_code
LEFT JOIN
	tbaadm.eab e
		ON e.acid = g.acid
		AND %(sync_date)s::DATE BETWEEN e.eod_date AND e.end_eod_date
WHERE
	g.acct_ownership <> 'O'
GROUP BY
	g.schm_type,
	g.schm_code,
	g.sol_id,
	g.gl_sub_head_code,
	g.bacid,
	g2.schm_desc,
	g.del_flg,
	g.acct_cls_flg
HAVING
	COALESCE(SUM(g.clr_bal_amt), 0) <> 0
	OR COALESCE(SUM(e.tran_date_bal), 0) <> 0
ORDER BY
	acct_category,
	schm_type,
	schm_code,
	gl_sub_head_code
"""


class ProfitandLossReport(Document):
	pass


def execute_pl_report_bulk_insert(records: list, chunk_size: int = 5000) -> None:
	"""Direct DB-to-DB bulk INSERT into tabProfit and Loss Report without ORM overhead."""
	if not records:
		return

	db_type = getattr(frappe.db, "db_type", None) or "mariadb"
	row_placeholder = (
		"(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
		" %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
	)

	for i in range(0, len(records), chunk_size):
		chunk = records[i : i + chunk_size]
		placeholders = ", ".join([row_placeholder] * len(chunk))
		flattened_params = [val for row in chunk for val in row]

		if db_type == "mariadb":
			sql = f"""
			INSERT IGNORE INTO `tabProfit and Loss Report` (
				`name`, `creation`, `modified`, `modified_by`, `owner`, `docstatus`, `idx`,
				`report_date`, `acct_category`, `schm_type`, `schm_code`, `sol_id`,
				`gl_sub_head_code`, `bacid`, `acct_name`, `clr_bal_amt`, `balance`,
				`schm_desc`, `acct_cls_flg`, `del_flg`, `schedule`, `sub_schedule`
			) VALUES {placeholders};
			"""
		else:
			sql = f"""
			INSERT INTO "tabProfit and Loss Report" (
				"name", "creation", "modified", "modified_by", "owner", "docstatus", "idx",
				"report_date", "acct_category", "schm_type", "schm_code", "sol_id",
				"gl_sub_head_code", "bacid", "acct_name", "clr_bal_amt", "balance",
				"schm_desc", "acct_cls_flg", "del_flg", "schedule", "sub_schedule"
			) VALUES {placeholders} ON CONFLICT DO NOTHING;
			"""
		frappe.db.sql(sql, flattened_params)


def get_gl_schedule_map() -> dict:
	"""Map gl_sub_head_code -> (schedule, sub_schedule) from GL Mapping."""
	mappings = frappe.get_all(
		"GL Mapping",
		fields=["gl_sub_head_code", "schedule", "sub_schedule"],
	)
	return {m.gl_sub_head_code: (m.schedule, m.sub_schedule) for m in mappings}


@frappe.whitelist()
def update_gl_mapping(report_date=None):
	"""Re-apply current GL Mapping to existing Profit and Loss Report rows (background).

	If report_date is given, only rows with that report_date are updated;
	otherwise all rows are updated.
	"""
	frappe.enqueue(
		"custom_report.custom_report.doctype.profit_and_loss_report.profit_and_loss_report._apply_gl_mapping",
		queue="long",
		timeout=7200,
		report_date=report_date,
	)
	return {"status": "queued"}


def _apply_gl_mapping(report_date=None):
	params = []
	date_clause = ""
	if report_date:
		params.append(report_date)
		date_clause = "pl.report_date = %s AND "

	frappe.db.sql(
		f"""
		UPDATE `tabProfit and Loss Report` pl
		JOIN `tabGL Mapping` gm
			ON gm.gl_sub_head_code = IF(pl.acct_category = 'OFFICE', pl.bacid, pl.gl_sub_head_code)
		SET pl.schedule = gm.schedule, pl.sub_schedule = gm.sub_schedule
		WHERE {date_clause}gm.gl_sub_head_code IS NOT NULL
		""",
		params,
	)
	frappe.db.sql(
		f"""
		UPDATE `tabProfit and Loss Report` pl
		LEFT JOIN `tabGL Mapping` gm
			ON gm.gl_sub_head_code = IF(pl.acct_category = 'OFFICE', pl.bacid, pl.gl_sub_head_code)
		SET pl.schedule = NULL, pl.sub_schedule = NULL
		WHERE {date_clause}gm.gl_sub_head_code IS NULL
		""",
		params,
	)
	frappe.db.commit()
	return {"status": "completed"}


@frappe.whitelist()
def refresh_pl_gl_mapping(month=None, report_date=None):
	"""Re-apply GL Mapping to Profit and Loss Report rows for a given month.

	month: 'YYYY-MM' (e.g. '2026-09'). If omitted, derived from report_date or defaults to 2026-09.
	Prints progress and counts of records found/updated.
	"""
	import calendar
	import datetime

	if not month and report_date:
		month = str(report_date)[:7]
	if not month:
		month = "2026-09"

	year, mon = month.split("-")
	year_i, mon_i = int(year), int(mon)
	last_day = calendar.monthrange(year_i, mon_i)[1]
	start = f"{year}-{mon}-01"
	end = f"{year}-{mon}-{last_day:02d}"

	total = frappe.db.count("Profit and Loss Report", {"report_date": ["between", [start, end]]})
	print(f"Month {month}: {total} Profit and Loss Report records found.")

	names = frappe.get_all(
		"Profit and Loss Report",
		filters={"report_date": ["between", [start, end]]},
		pluck="name",
	)
	chunk = 500
	processed = 0
	for i in range(0, len(names), chunk):
		batch = names[i:i + chunk]
		placeholders = ",".join(["%s"] * len(batch))
		frappe.db.sql(
			f"""
			UPDATE `tabProfit and Loss Report` pl
			JOIN `tabGL Mapping` gm
				ON gm.gl_sub_head_code = IF(pl.acct_category = 'OFFICE', pl.bacid, pl.gl_sub_head_code)
			SET pl.schedule = gm.schedule, pl.sub_schedule = gm.sub_schedule
			WHERE pl.name IN ({placeholders}) AND gm.gl_sub_head_code IS NOT NULL
			""",
			batch,
		)
		frappe.db.sql(
			f"""
			UPDATE `tabProfit and Loss Report` pl
			LEFT JOIN `tabGL Mapping` gm
				ON gm.gl_sub_head_code = IF(pl.acct_category = 'OFFICE', pl.bacid, pl.gl_sub_head_code)
			SET pl.schedule = NULL, pl.sub_schedule = NULL
			WHERE pl.name IN ({placeholders}) AND gm.gl_sub_head_code IS NULL
			""",
			batch,
		)
		processed += len(batch)
		pct = int(processed / total * 100) if total else 100
		print(f"Progress: {min(processed, total)}/{total} records processed ({pct}%)")
	frappe.db.commit()
	print(f"Done. {total} records in {month} re-mapped to GL Mapping.")
	return {"status": "completed", "month": month, "total": total, "updated": total}


def _build_pl_update_plan(file_content, filename=""):
	"""Parse an uploaded template file and match rows against existing records (NO writes).

	Matched on Date (report_date) + SOL ID (sol_id) + BACID / GL Sub Head Code.
	Empty cells are skipped, so only fields with values are updated per record.

	Returns (plan, matched, not_found, skipped, total_rows) where plan is a list of (row_name, updates).
	Raises ValueError with a user-facing message when the template is invalid.
	"""
	import base64
	import csv
	import datetime
	import io

	content = base64.b64decode(file_content)
	name = (filename or "").lower()

	if name.endswith((".xlsx", ".xls")):
		import openpyxl

		wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
		ws = wb.active
		all_rows = [
			[("" if c is None else str(c)).strip() for c in row]
			for row in ws.iter_rows(values_only=True)
		]
	else:
		text = content.decode("utf-8-sig", errors="replace")
		all_rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text))]

	all_rows = [row for row in all_rows if any(row)]
	if not all_rows:
		return [], 0, 0, 0, 0

	meta = frappe.get_meta("Profit and Loss Report")
	valid_fields = {f.fieldname for f in meta.fields}
	label_map = {
		(f.label or "").strip().lower(): f.fieldname
		for f in meta.fields
		if f.label
	}

	def resolve(header):
		header = header.strip()
		if header in valid_fields:
			return header
		return label_map.get(header.lower())

	header_row = [resolve(h) for h in all_rows[0]]
	if "report_date" not in header_row or ("gl_sub_head_code" not in header_row and "bacid" not in header_row):
		raise ValueError("Template must include Date and GL Sub Head Code (or BACID) columns")

	def norm_sol(value):
		s = str(value or "").strip()
		if s.endswith(".0"):
			s = s[:-2]
		return s.lstrip("0")

	def norm_date(value):
		s = str(value or "").strip()
		if not s:
			return ""
		s = s.split(" ")[0]
		for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y"):
			try:
				return datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
			except ValueError:
				continue
		return s

	# Group file rows by report_date so each date is scanned only once
	by_date = {}
	skipped = 0
	for row in all_rows[1:]:
		data = {
			field: (row[i] if i < len(row) else "")
			for i, field in enumerate(header_row)
			if field
		}
		rdate = norm_date(data.get("report_date"))
		code = norm_sol(data.get("gl_sub_head_code"))
		bacid = norm_sol(data.get("bacid"))
		if not rdate or (not code and not bacid):
			skipped += 1
			continue
		by_date.setdefault(rdate, []).append((norm_sol(data.get("sol_id")), code, bacid, data))

	plan = []
	matched = 0
	not_found = 0
	total_rows = max(len(all_rows) - 1, 0)
	for rdate, entries in by_date.items():
		existing = frappe.get_all(
			"Profit and Loss Report",
			filters={"report_date": rdate},
			fields=["name", "sol_id", "gl_sub_head_code", "bacid"],
		)
		lookup = {}
		for e in existing:
			sol = norm_sol(e.sol_id)
			gl = norm_sol(e.gl_sub_head_code)
			ba = norm_sol(e.bacid)
			lookup[(sol, gl, ba)] = e.name
			if ba:
				# allow matching on SOL ID + BACID when file has no GL code
				lookup.setdefault((sol, "", ba), e.name)
			if gl:
				# allow matching on SOL ID + GL code when file has no BACID
				lookup.setdefault((sol, gl, ""), e.name)

		for sol, code, bacid, data in entries:
			row_name = lookup.get((sol, code, bacid))
			if not row_name and code and bacid:
				# exact combo failed: try one-sided matches
				row_name = lookup.get((sol, code, "")) or lookup.get((sol, "", bacid))
			if not row_name and not sol:
				# SOL missing in file: match on date + GL code / BACID only
				matches = [
					e.name
					for e in existing
					if (code and norm_sol(e.gl_sub_head_code) == code)
					or (bacid and norm_sol(e.bacid) == bacid)
				]
				if len(matches) == 1:
					row_name = matches[0]
			if not row_name:
				not_found += 1
				continue
			matched += 1
			updates = {
				f: data[f]
				for f in data
				if f not in ("report_date", "sol_id", "gl_sub_head_code", "bacid")
				and f in valid_fields
				and str(data[f]).strip() != ""
			}
			if not updates:
				continue
			plan.append((row_name, updates))

	return plan, matched, not_found, skipped, total_rows


@frappe.whitelist()
def preview_pl_update(file_content, filename=""):
	"""Dry-run: report how many file rows match doctype records, without changing any data."""
	try:
		plan, matched, not_found, skipped, total_rows = _build_pl_update_plan(file_content, filename)
	except ValueError as e:
		return {"status": "error", "message": str(e)}
	return {
		"status": "success",
		"total_rows": total_rows,
		"matched": matched,
		"not_matched": not_found,
		"skipped": skipped,
		"will_update": len(plan),
	}


@frappe.whitelist()
def import_pl_data(file_content, filename=""):
	"""Update Profit and Loss Report doctype rows from an uploaded template file.

	Matched on Date (report_date) + SOL ID (sol_id) + BACID / GL Sub Head Code.
	Empty cells are skipped, so only fields with values are updated per record.
	Other file columns update the corresponding doctype fields (only fields
	that exist on the doctype). Does NOT touch the DR database.
	"""
	try:
		plan, _matched, not_found, skipped, _total = _build_pl_update_plan(file_content, filename)
	except ValueError as e:
		return {"status": "error", "message": str(e)}

	updated_records = []
	for row_name, updates in plan:
		frappe.db.set_value("Profit and Loss Report", row_name, updates, update_modified=False)
		updated_records.append(row_name)

	frappe.db.commit()
	return {
		"status": "success",
		"updated": len(updated_records),
		"not_found": not_found,
		"skipped": skipped,
		"updated_records": updated_records,
	}


@frappe.whitelist()
def get_pl_sheet_names(file_content, filename=""):
	"""Return sheet names of an uploaded Excel template (base64 content)."""
	import base64
	import io

	import openpyxl

	content = base64.b64decode(file_content)
	name = (filename or "").lower()
	if not name.endswith((".xlsx", ".xls")):
		return {"status": "error", "message": "Only Excel files (.xlsx / .xls) are supported"}
	wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
	return {"status": "success", "sheet_names": list(wb.sheetnames or [])}


@frappe.whitelist()
def validate_pl_record(file_content, filename="", sheet_name=None):
	"""Validate an uploaded template for header match + field format (no writes)."""
	import base64
	import csv
	import datetime
	import io

	import openpyxl

	content = base64.b64decode(file_content)
	name = (filename or "").lower()

	if name.endswith((".xlsx", ".xls")):
		wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
		ws = wb[sheet_name] if sheet_name and sheet_name in (wb.sheetnames or []) else wb.active
		all_rows = [
			[("" if c is None else str(c)).strip() for c in row]
			for row in ws.iter_rows(values_only=True)
		]
	else:
		text = content.decode("utf-8-sig", errors="replace")
		all_rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text))]

	all_rows = [row for row in all_rows if any(row)]
	if len(all_rows) < 2:
		return {"status": "error", "valid": False, "errors": ["Template must include a header row and at least one data row"]}

	meta = frappe.get_meta("Profit and Loss Report")
	valid_fields = {f.fieldname for f in meta.fields}
	field_type = {f.fieldname: f.fieldtype for f in meta.fields}
	label_map = {
		(f.label or "").strip().lower(): f.fieldname
		for f in meta.fields
		if f.label
	}

	def resolve(header):
		header = header.strip()
		if header in valid_fields:
			return header
		return label_map.get(header.lower())

	header_row = [resolve(h) for h in all_rows[0]]
	errors = []
	unknown = [h for h, r in zip(all_rows[0], header_row) if not r]
	if unknown:
		errors.append("Unknown column(s): " + ", ".join(unknown))

	numeric_types = {"Currency", "Float", "Int"}
	date_types = {"Date", "Datetime"}

	def check_value(field, value):
		if value is None or str(value).strip() == "":
			return None
		v = str(value).strip()
		if field_type.get(field) in numeric_types:
			try:
				float(v)
			except (ValueError, TypeError):
				return f"{field}: '{v}' is not a valid number"
		if field_type.get(field) in date_types:
			s = v.split(" ")[0]
			ok = False
			for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y"):
				try:
					datetime.datetime.strptime(s, fmt)
					ok = True
					break
				except ValueError:
					continue
			if not ok:
				return f"{field}: '{v}' is not a valid date"
		return None

	for ri, row in enumerate(all_rows[1:], start=2):
		data = {
			field: (row[i] if i < len(row) else "")
			for i, field in enumerate(header_row)
			if field
		}
		for field, value in data.items():
			err = check_value(field, value)
			if err:
				errors.append(f"Row {ri}: {err}")

	return {
		"status": "success",
		"valid": len(errors) == 0,
		"errors": errors,
		"total_rows": len(all_rows) - 1,
		"sheet_names": list(getattr(wb, "sheetnames", []) or []) if name.endswith((".xlsx", ".xls")) else [],
	}


@frappe.whitelist()
def insert_pl_record(file_content, filename="", sheet_name=None, report_date=None):
	"""Create a new Profit and Loss Report record from an uploaded template row.

	Empty cells are skipped; only fields with values are set on the new record.
	"""
	import base64
	import csv
	import datetime
	import io

	import openpyxl

	content = base64.b64decode(file_content)
	name = (filename or "").lower()

	if name.endswith((".xlsx", ".xls")):
		wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
		ws = wb[sheet_name] if sheet_name and sheet_name in (wb.sheetnames or []) else wb.active
		all_rows = [
			[("" if c is None else str(c)).strip() for c in row]
			for row in ws.iter_rows(values_only=True)
		]
	else:
		text = content.decode("utf-8-sig", errors="replace")
		all_rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text))]

	all_rows = [row for row in all_rows if any(row)]
	if len(all_rows) < 2:
		return {"status": "error", "message": "Template must include a header row and at least one data row"}

	meta = frappe.get_meta("Profit and Loss Report")
	valid_fields = {f.fieldname for f in meta.fields}
	label_map = {
		(f.label or "").strip().lower(): f.fieldname
		for f in meta.fields
		if f.label
	}

	def resolve(header):
		header = header.strip()
		if header in valid_fields:
			return header
		return label_map.get(header.lower())

	header_row = [resolve(h) for h in all_rows[0]]

	created_records = []
	skipped = 0
	failed = 0
	for ri, row in enumerate(all_rows[1:], start=2):
		data = {
			field: (row[i] if i < len(row) else "")
			for i, field in enumerate(header_row)
			if field
		}

		rdate = str(data.get("report_date") or "").strip()
		if rdate:
			rdate = rdate.split(" ")[0]
			for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y"):
				try:
					rdate = datetime.datetime.strptime(rdate, fmt).strftime("%Y-%m-%d")
					break
				except ValueError:
					continue
		if not rdate:
			rdate = report_date
		if not rdate:
			skipped += 1
			continue

		try:
			doc = frappe.new_doc("Profit and Loss Report")
			for field, value in data.items():
				if field == "report_date" or field not in valid_fields:
					continue
				if value is None or str(value).strip() == "":
					continue
				if field in ("clr_bal_amt", "balance"):
					try:
						value = float(str(value).strip())
					except (ValueError, TypeError):
						value = None
				setattr(doc, field, value)
			doc.report_date = rdate
			doc.insert()
			created_records.append(doc.name)
		except Exception:
			failed += 1

	frappe.db.commit()
	return {
		"status": "success",
		"created": len(created_records),
		"skipped": skipped,
		"failed": failed,
		"new_records": created_records[:50],
	}


@frappe.whitelist()
def import_gl_mapping(file_content, filename=""):
	"""Create/Update GL Mapping records from an uploaded CSV/XLSX file (base64 content)."""
	import base64
	import csv
	import io

	content = base64.b64decode(file_content)
	name = (filename or "").lower()

	if name.endswith((".xlsx", ".xls")):
		import openpyxl

		wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
		ws = wb.active
		all_rows = [
			[("" if c is None else str(c)).strip() for c in row]
			for row in ws.iter_rows(values_only=True)
		]
	else:
		text = content.decode("utf-8-sig", errors="replace")
		all_rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text))]

	all_rows = [row for row in all_rows if any(row)]
	if not all_rows:
		return {"status": "empty", "created": 0, "updated": 0, "skipped": 0}

	meta = frappe.get_meta("GL Mapping")
	valid_fields = {f.fieldname for f in meta.fields}
	label_map = {
		(f.label or "").strip().lower(): f.fieldname
		for f in meta.fields
		if f.label
	}

	def resolve(header):
		header = header.strip()
		if header in valid_fields:
			return header
		return label_map.get(header.lower())

	header_row = [resolve(h) for h in all_rows[0]]

	created = updated = skipped = 0
	for row in all_rows[1:]:
		data = {
			field: (row[i] if i < len(row) else "")
			for i, field in enumerate(header_row)
			if field
		}
		code = (data.get("gl_sub_head_code") or "").strip()
		if not code:
			skipped += 1
			continue
		data["gl_sub_head_code"] = code

		existing = frappe.db.exists("GL Mapping", {"gl_sub_head_code": code})
		if existing:
			doc = frappe.get_doc("GL Mapping", existing)
			for field in ("gl_name", "schedule", "sub_schedule"):
				if field in data:
					setattr(doc, field, data[field])
			doc.save(ignore_permissions=True)
			updated += 1
		else:
			doc = frappe.new_doc("GL Mapping")
			for field, value in data.items():
				if field in valid_fields:
					setattr(doc, field, value)
			doc.insert(ignore_permissions=True)
			created += 1

	frappe.db.commit()
	return {"status": "success", "created": created, "updated": updated, "skipped": skipped}


@frappe.whitelist()
def delete_gl_mapping():
	"""Delete all GL Mapping records."""
	frappe.db.sql("delete from `tabGL Mapping`")
	frappe.db.commit()
	return {"status": "success"}


def send_email_notification(status, sync_date, details_or_error=""):
	recipients = ["talib.s@sahayogmultistate.com", "atul.n@sahayogmultistate.com"]
	subject = f"Profit and Loss Report Sync Status - {sync_date}"

	if status == "Success":
		message = f"""
		<p>Dear Team,</p>
		<p>The daily automated sync for <b>Profit and Loss Report</b> has completed successfully.</p>
		<table border="1" cellpadding="6" style="border-collapse: collapse; border-color: #cbd5e1;">
			<tr style="background-color: #f8fafc;">
				<th>Parameter</th>
				<th>Value</th>
			</tr>
			<tr>
				<td><b>Sync Target Date</b></td>
				<td>{sync_date}</td>
			</tr>
			<tr>
				<td><b>Status</b></td>
				<td style="color: green; font-weight: bold;">SUCCESS</td>
			</tr>
			<tr>
				<td><b>Records Saved</b></td>
				<td>{details_or_error}</td>
			</tr>
			<tr>
				<td><b>Execution Time</b></td>
				<td>{frappe.utils.now_datetime().strftime('%d-%m-%Y %I:%M %p')}</td>
			</tr>
		</table>
		<br>
		<p>Regards,<br>Sahayog System Automation</p>
		"""
	else:
		message = f"""
		<p>Dear Team,</p>
		<p style="color: red; font-weight: bold;">WARNING: The daily automated sync for Profit and Loss Report has FAILED.</p>
		<table border="1" cellpadding="6" style="border-collapse: collapse; border-color: #cbd5e1;">
			<tr style="background-color: #f8fafc;">
				<th>Parameter</th>
				<th>Value</th>
			</tr>
			<tr>
				<td><b>Sync Target Date</b></td>
				<td>{sync_date}</td>
			</tr>
			<tr>
				<td><b>Status</b></td>
				<td style="color: red; font-weight: bold;">FAILED</td>
			</tr>
			<tr>
				<td><b>Error Details</b></td>
				<td><pre style="color: red;">{details_or_error}</pre></td>
			</tr>
			<tr>
				<td><b>Execution Time</b></td>
				<td>{frappe.utils.now_datetime().strftime('%d-%m-%Y %I:%M %p')}</td>
			</tr>
		</table>
		<br>
		<p>Please check the scheduler logs or Finacle DB Credentials setting.</p>
		<br>
		<p>Regards,<br>Sahayog System Automation</p>
		"""

	try:
		frappe.sendmail(
			recipients=recipients,
			subject=subject,
			message=message,
			delayed=False,
		)
	except Exception as e:
		frappe.log_error(f"Profit and Loss Report Sync Email Error: {e}", "Email Error")


def daily_sync_profit_and_loss_report(sync_date=None):
	if sync_date is None:
		from frappe.utils import add_days, cint, today

		sync_enabled = cint(frappe.db.get_single_value("Drishti Settings", "auto_sync"))
		if not sync_enabled:
			frappe.logger("scheduler").info(
				"Daily Profit and Loss Report Sync: Sync is disabled in Drishti Settings. Skipping execution."
			)
			return

		# Sync data for yesterday (today - 1 day)
		sync_date = add_days(today(), -1)
		frappe.log_error("Starting Daily Profit and Loss Report Sync for: " + sync_date, "Profit and Loss Report Sync")
		try:
			sync_profit_and_loss_data(sync_date)
			count = frappe.db.count("Profit and Loss Report", {"report_date": sync_date})
			frappe.log_error(
				"Successfully synced Profit and Loss Report for: " + sync_date, "Profit and Loss Report Sync"
			)
			send_email_notification("Success", sync_date, str(count))
		except Exception as e:
			frappe.log_error("Failed to sync Profit and Loss Report: " + str(e), "Profit and Loss Report Sync Error")
			send_email_notification("Failed", sync_date, str(e))
		return

	sync_profit_and_loss_data(str(sync_date))
	return frappe.db.count("Profit and Loss Report", {"report_date": str(sync_date)})


@frappe.whitelist()
def sync_profit_and_loss_data(sync_date):
	import time

	conn = None
	try:
		max_retries = 5
		rows = []

		for attempt in range(max_retries):
			try:
				conn = get_dr_connection()
				with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
					try:
						cur.execute("SET statement_timeout = 0;")
					except Exception:
						pass
					cur.execute(TRIAL_BALANCE_QUERY, {"sync_date": sync_date})
					rows = cur.fetchall()
				break
			except Exception as e:
				err_str = str(e).lower()
				is_recovery_conflict = any(
					term in err_str
					for term in [
						"conflict with recovery",
						"canceling statement",
						"querycanceled",
						"serializationfailure",
						"55006",
						"40001",
					]
				)
				if is_recovery_conflict and attempt < max_retries - 1:
					retry_delay = (attempt + 1) * 3
					frappe.log_error(
						f"DR DB Query Conflict (Attempt {attempt + 1}/{max_retries}). Retrying in {retry_delay}s...",
						"Profit and Loss Report Sync Retry",
					)
					if conn:
						try:
							conn.close()
						except Exception:
							pass
					time.sleep(retry_delay)
				else:
					raise

		# Delete existing records for this date
		frappe.db.delete("Profit and Loss Report", {"report_date": sync_date})

		from frappe.utils import now_datetime

		now_time = now_datetime()
		session_user = (
			getattr(frappe.session, "user", "Administrator")
			if getattr(frappe, "session", None)
			else "Administrator"
		)

		gl_map = get_gl_schedule_map()

		bulk_data = []
		for row in rows:
			# OFFICE: match bacid to GL Mapping gl_sub_head_code
			# CUSTOMER: match gl_sub_head_code to GL Mapping gl_sub_head_code
			map_key = row["bacid"] if row["acct_category"] == "OFFICE" else row["gl_sub_head_code"]
			schedule, sub_schedule = gl_map.get(map_key, (None, None))

			bulk_data.append(
				(
					frappe.generate_hash(length=16),
					now_time,
					now_time,
					session_user,
					session_user,
					0,
					0,
					sync_date,
					row["acct_category"],
					row["schm_type"],
					row["schm_code"],
					row["sol_id"],
					row["gl_sub_head_code"],
					row["bacid"],
					row["acct_name"],
					row["clr_bal_amt"],
					row["balance"],
					row["schm_desc"],
					row["acct_cls_flg"],
					row["del_flg"],
					schedule,
					sub_schedule,
				)
			)

		execute_pl_report_bulk_insert(bulk_data, chunk_size=5000)
		frappe.db.commit()
		return "Success"
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Profit and Loss Report Sync Error")
		frappe.throw(f"An error occurred during sync: {str(e)}")
	finally:
		if conn:
			conn.close()


# Schedule 16 sub-schedules whose Yearly/Monthly columns show
# "full previous month total + this month total" instead of the usual values.
COMBINED_SUB_SCHEDULES = ("Commission Expenses", "Salary Expenses")


@frappe.whitelist()
def get_pl_summary(report_date=None, sol_id=None, zones=None):
	"""Sum balance grouped by schedule/sub_schedule for schedules >= 13."""
	import json
	import hashlib

	_cache_key = None
	try:
		_cache_key = "plsum:" + hashlib.sha256(
			json.dumps([str(report_date or ""), sol_id or "", str(zones or ""), frappe.session.user], sort_keys=True).encode()
		).hexdigest()
		_cached = frappe.cache().get_value(_cache_key, expires=True)
		if _cached is not None:
			return _cached
	except Exception:
		_cache_key = None

	filters = ["COALESCE(schedule, '') != ''"]
	params = []
	yearly_select = "SUM(balance) AS yearly_balance"
	monthly_select = "SUM(balance) AS monthly_balance"
	combined_select = "0 AS combined_balance"
	select_prefix = []
	combined_enabled = False
	if report_date:
		import datetime as _dt

		dt = frappe.utils.getdate(report_date)
		month_start = dt.replace(day=1)
		prev_month_end = month_start - _dt.timedelta(days=1)
		prev_month_start = prev_month_end.replace(day=1)
		prev_prev_month_end = prev_month_start - _dt.timedelta(days=1)
		filters.append("report_date BETWEEN %s AND %s")
		params.extend([prev_prev_month_end, report_date])
		yearly_select = "SUM(CASE WHEN report_date = %s THEN balance ELSE 0 END) AS yearly_balance"
		monthly_select = (
			"SUM(CASE WHEN report_date = %s THEN balance ELSE 0 END)"
			" - SUM(CASE WHEN report_date = %s THEN balance ELSE 0 END)"
			" AS monthly_balance"
		)
		# Commission & Salary Expenses (Schedule 16): full previous month + this month,
		# i.e. balance(report_date) - balance(day before previous month).
		combined_select = (
			"SUM(CASE WHEN schedule LIKE %s AND sub_schedule IN (%s, %s) THEN"
			" (CASE WHEN report_date = %s THEN balance"
			"  WHEN report_date = %s THEN 0 - balance"
			"  ELSE 0 END)"
			" ELSE 0 END) AS combined_balance"
		)
		combined_enabled = True
		select_prefix = [
			report_date,
			prev_month_end,
			report_date,
			"%Schedule 16%",
			COMBINED_SUB_SCHEDULES[0],
			COMBINED_SUB_SCHEDULES[1],
			report_date,
			prev_prev_month_end,
		]
	if sol_id:
		search_val = sol_id.strip()
		if search_val.isdigit():
			exact_sols = {search_val, search_val.lstrip("0"), search_val.zfill(4), search_val.zfill(5), search_val.zfill(6)}
			placeholders = ", ".join(["%s"] * len(exact_sols))
			filters.append(f"sol_id IN ({placeholders})")
			params.extend(list(exact_sols))
		else:
			matched_branches = frappe.db.sql(
				"""
				SELECT DISTINCT name, sol_id
				FROM `tabSahayog Branch`
				WHERE name LIKE %s OR sol_id LIKE %s OR branch LIKE %s
				""",
				(f"%{search_val}%", f"%{search_val}%", f"%{search_val}%"),
				as_dict=True,
			)
			matching_sols = set()
			for b in matched_branches:
				if b.name:
					matching_sols.add(str(b.name))
					matching_sols.add(str(b.name).lstrip("0"))
				if b.sol_id:
					matching_sols.add(str(b.sol_id))
					matching_sols.add(str(b.sol_id).lstrip("0"))

			search_conditions = []
			if matching_sols:
				placeholders = ", ".join(["%s"] * len(matching_sols))
				search_conditions.append(f"sol_id IN ({placeholders})")
				params.extend(list(matching_sols))
			search_conditions.append("sub_schedule LIKE %s")
			params.append(f"%{search_val}%")
			search_conditions.append("schedule LIKE %s")
			params.append(f"%{search_val}%")

			filters.append(f"({' OR '.join(search_conditions)})")

	# Parse zones if provided
	zone_list = []
	if zones:
		if isinstance(zones, str):
			try:
				parsed = json.loads(zones)
				if isinstance(parsed, list):
					zone_list = [z for z in parsed if z and str(z).lower() != "all"]
				elif parsed and str(parsed).lower() != "all":
					zone_list = [str(parsed)]
			except Exception:
				zone_list = [z.strip() for z in zones.split(",") if z.strip() and z.strip().lower() != "all"]
		elif isinstance(zones, (list, tuple)):
			zone_list = [z for z in zones if z and str(z).lower() != "all"]

	if zone_list:
		branches = frappe.db.sql(
			"""
			SELECT DISTINCT name, sol_id
			FROM `tabSahayog Branch`
			WHERE zone IN ({placeholders})
			""".format(placeholders=", ".join(["%s"] * len(zone_list))),
			tuple(zone_list),
			as_dict=True,
		)
		matching_sols = set()
		for b in branches:
			if b.name:
				matching_sols.add(str(b.name))
				matching_sols.add(str(b.name).lstrip("0"))
			if b.sol_id:
				matching_sols.add(str(b.sol_id))
				matching_sols.add(str(b.sol_id).lstrip("0"))
		if matching_sols:
			placeholders = ", ".join(["%s"] * len(matching_sols))
			filters.append(f"sol_id IN ({placeholders})")
			params.extend(list(matching_sols))
		else:
			filters.append("1 = 0")

	# Apply user report permissions if restricted
	try:
		from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import (
			get_user_report_permissions,
			get_permitted_sol_ids_for_user,
		)
		user = frappe.session.user
		perms = get_user_report_permissions(user)
		if perms.get("is_restricted"):
			permitted_sols = get_permitted_sol_ids_for_user(perms)
			if permitted_sols is not None:
				if not permitted_sols:
					filters.append("1 = 0")
				else:
					placeholders = ", ".join(["%s"] * len(permitted_sols))
					filters.append(f"sol_id IN ({placeholders})")
					params.extend(permitted_sols)
	except Exception:
		pass

	rows = frappe.db.sql(
		"""
		SELECT schedule, sub_schedule, {monthly_select}, {yearly_select}, {combined_select}
		FROM `tabProfit and Loss Report`
		WHERE {conditions}
		GROUP BY schedule, sub_schedule
		""".format(
			conditions=" AND ".join(filters),
			yearly_select=yearly_select,
			monthly_select=monthly_select,
			combined_select=combined_select,
		),
		tuple(select_prefix + params),
		as_dict=True,
	)

	import re

	def sched_num(s):
		m = re.search(r"Schedule\s*(\d+)", s or "")
		if m:
			return int(m.group(1))
		schedule_key = (s or "").strip().upper().replace("DEPSOITS", "DEPOSITS")
		aliases = {
			"INT INC ON LOANS": 13,
			"OTHER FEE INCOME": 14,
			"INT EXP ON DEPOSITS": 15,
			"INT EXP ON DEPSOITS": 15,  # tolerate existing typo
			"OPERATING EXPENSES": 16,
		}
		if schedule_key in aliases:
			return aliases[schedule_key]
		# Misspelled variant check on original key too
		original_key = (s or "").strip().upper()
		if original_key in aliases:
			return aliases[original_key]
		return None

	schedules = {}
	combined_names = {name.lower() for name in COMBINED_SUB_SCHEDULES}
	for r in rows:
		num = sched_num(r.schedule)
		if num is None or num < 13:
			continue
		is_salary = (num == 16)
		sub_name = (r.sub_schedule or "").strip()
		# Commission / Salary Expenses in Schedule 16 -> prev month total + this month total
		is_combined = (
			combined_enabled
			and is_salary
			and sub_name.lower() in combined_names
		)
		if is_combined:
			total_balance = flt(r.combined_balance)
			monthly_balance = flt(r.combined_balance)
		elif is_salary:
			total_balance = flt(r.yearly_balance)
			monthly_balance = flt(r.monthly_balance)
		else:
			total_balance = flt(r.yearly_balance)
			monthly_balance = flt(r.monthly_balance)
		schedules.setdefault(
			num,
			{"schedule": r.schedule.strip(), "schedule_number": num, "sub_schedules": []},
		)["sub_schedules"].append(
			{
				"sub_schedule": sub_name or "-",
				"total_balance": total_balance,
				"monthly_balance": monthly_balance,
			}
		)

	result = []
	for num in sorted(schedules):
		entry = schedules[num]
		entry["sub_schedules"].sort(key=lambda x: x["sub_schedule"])
		entry["total_balance"] = sum(s["total_balance"] for s in entry["sub_schedules"])
		entry["monthly_balance"] = sum(s["monthly_balance"] for s in entry["sub_schedules"])
		result.append(entry)
	if _cache_key:
		try:
			frappe.cache().set_value(_cache_key, result, expires_in_sec=300)
		except Exception:
			pass
	return result


@frappe.whitelist()
def get_latest_pl_date():
	"""Return the latest report_date present in Profit and Loss Report."""
	return frappe.db.get_value(
		"Profit and Loss Report", {}, "report_date", order_by="report_date desc"
	)


@frappe.whitelist()
def resolve_branch_label(query=None):
	"""Resolve a search query to 'branch name (sol id)' label, or match count."""
	q = (query or "").strip()
	if not q:
		return None
	if q.isdigit():
		variants = sorted({q, q.lstrip("0") or q, q.zfill(4), q.zfill(5), q.zfill(6)})
		ph = ", ".join(["%s"] * len(variants))
		row = frappe.db.sql(
			"""
			SELECT branch, sol_id FROM `tabSahayog Branch`
			WHERE sol_id IN ({ph}) OR name IN ({ph})
			LIMIT 1
			""".format(ph=ph),
			tuple(list(variants) + list(variants)),
			as_dict=True,
		)
		if row and row[0].branch:
			return f"{row[0].branch} ({row[0].sol_id or q})"
		return None
	rows = frappe.db.sql(
		"""
		SELECT DISTINCT branch, sol_id FROM `tabSahayog Branch`
		WHERE name LIKE %s OR sol_id LIKE %s OR branch LIKE %s
		""",
		(f"%{q}%", f"%{q}%", f"%{q}%"),
		as_dict=True,
	)
	if len(rows) == 1:
		return f"{rows[0].branch} ({rows[0].sol_id})" if rows[0].sol_id else (rows[0].branch or None)
	if len(rows) > 1:
		return f"{len(rows)} branches matched"
	return None


def _get_fd_dd_collection_by_sol(report_date, sol_id=None, zones=None):
	"""Return FD + DD collection totals (and FD/DD split) for Balance Sheet Collection."""
	if not report_date:
		return {"total": 0.0, "fd": 0.0, "dd": 0.0}

	report_date_str = frappe.utils.getdate(report_date).strftime("%Y-%m-%d")
	matching_sols = None

	def add_branch(branch):
		if matching_sols is None:
			return
		if branch.name:
			matching_sols.add(str(branch.name))
			matching_sols.add(str(branch.name).lstrip("0"))
		if branch.sol_id:
			matching_sols.add(str(branch.sol_id))
			matching_sols.add(str(branch.sol_id).lstrip("0"))

	if sol_id:
		search_val = sol_id.strip()
		if search_val:
			matching_sols = set()
			if search_val.isdigit():
				matching_sols.update({
					search_val,
					search_val.lstrip("0"),
					search_val.zfill(4),
					search_val.zfill(5),
					search_val.zfill(6),
				})
			else:
				matched_branches = frappe.db.sql(
					"""
					SELECT DISTINCT name, sol_id
					FROM `tabSahayog Branch`
					WHERE name LIKE %s OR sol_id LIKE %s OR branch LIKE %s
					""",
					(f"%{search_val}%", f"%{search_val}%", f"%{search_val}%"),
					as_dict=True,
				)
				for branch in matched_branches:
					add_branch(branch)
				# P&L `sol_id` can itself identify a branch even when Sahayog Branch name/sol matching differs.
				matching_sols.add(search_val)
				matching_sols.add(search_val.lstrip("0"))

	if zones:
		import json

		if isinstance(zones, str):
			try:
				parsed = json.loads(zones)
				if isinstance(parsed, list):
					zone_list = [z for z in parsed if z and str(z).lower() != "all"]
				elif parsed and str(parsed).lower() != "all":
					zone_list = [str(parsed)]
				else:
					zone_list = []
			except Exception:
				zone_list = [z.strip() for z in zones.split(",") if z.strip() and z.strip().lower() != "all"]
		elif isinstance(zones, (list, tuple)):
			zone_list = [z for z in zones if z and str(z).lower() != "all"]
		else:
			zone_list = []

		if zone_list:
			branches = frappe.db.sql(
				"""
				SELECT DISTINCT name, sol_id
				FROM `tabSahayog Branch`
				WHERE zone IN ({placeholders})
				""".format(placeholders=", ".join(["%s"] * len(zone_list))),
				tuple(zone_list),
				as_dict=True,
			)
			if matching_sols is None:
				matching_sols = set()
			zone_sols = set()
			for branch in branches:
				if branch.name:
					zone_sols.add(str(branch.name))
					zone_sols.add(str(branch.name).lstrip("0"))
				if branch.sol_id:
					zone_sols.add(str(branch.sol_id))
					zone_sols.add(str(branch.sol_id).lstrip("0"))
			if matching_sols is None:
				matching_sols = zone_sols
			else:
				matching_sols = matching_sols & zone_sols

	try:
		from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import (
			get_user_report_permissions,
			get_permitted_sol_ids_for_user,
		)

		perms = get_user_report_permissions(frappe.session.user)
		if perms.get("is_restricted"):
			permitted_sols = get_permitted_sol_ids_for_user(perms)
			if permitted_sols is not None:
				permitted_set = set()
				for sol in permitted_sols:
					value = str(sol).strip()
					permitted_set.add(value)
					permitted_set.add(value.lstrip("0"))
				if matching_sols is None:
					matching_sols = permitted_set
				elif permitted_set:
					matching_sols = matching_sols & permitted_set
				else:
					matching_sols = set()
	except Exception:
		pass

	if matching_sols is not None and not matching_sols:
		return {"total": 0.0, "fd": 0.0, "dd": 0.0, "products": {}}

	# Reuse GL Wise CH Report product classification (FD/DD/FD-MIS/RD/JLL RD/SMBG/CASA/SKBG etc.)
	products_totals = defaultdict(float)
	try:
		from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import get_gl_wise_ch_report_data

		gl_data = get_gl_wise_ch_report_data(report_date_str, frappe.session.user)
	except Exception:
		gl_data = {}

	def collect_sol_rows(rows):
		for row in rows or []:
			if row.get("type") == "sol":
				path = str(row.get("path") or "")
				sol_value = path.rsplit("/", 1)[-1].strip()
				sol_variants = {sol_value, sol_value.lstrip("0")}
				if matching_sols is not None and not (sol_variants & matching_sols):
					continue
				for product, amount in (row.get("products") or {}).items():
					products_totals[product] += flt(amount)
			collect_sol_rows(row.get("children") or [])

	collect_sol_rows(gl_data.get("product_wise") or [])
	products_totals = dict(products_totals)
	return {
		"total": products_totals.get("FD", 0.0) + products_totals.get("DD", 0.0),
		"fd": products_totals.get("FD", 0.0),
		"dd": products_totals.get("DD", 0.0),
		"products": products_totals,
	}


@frappe.whitelist()
def get_balance_sheet_summary(report_date=None, sol_id=None, zones=None):
	"""Sum balance grouped by schedule/sub_schedule for schedules 3 and 9, with MTD daily average."""
	import json
	import datetime
	import hashlib

	_cache_key = None
	try:
		_cache_key = "bssum:" + hashlib.sha256(
			json.dumps([str(report_date or ""), sol_id or "", str(zones or ""), frappe.session.user], sort_keys=True).encode()
		).hexdigest()
		_cached = frappe.cache().get_value(_cache_key, expires=True)
		if _cached is not None:
			return _cached
	except Exception:
		_cache_key = None

	if not report_date:
		report_date = get_latest_pl_date() or frappe.datetime.add_days(frappe.datetime.get_today(), -1)

	if isinstance(report_date, str):
		try:
			dt = datetime.datetime.strptime(report_date, "%Y-%m-%d").date()
		except Exception:
			dt = frappe.utils.getdate(report_date)
	else:
		dt = frappe.utils.getdate(report_date)

	report_date_str = dt.strftime("%Y-%m-%d")
	month_start_str = dt.replace(day=1).strftime("%Y-%m-%d")
	days_count = max(dt.day, 1)
	if dt.month >= 4:
		fy_start = dt.replace(month=4, day=1)
	else:
		fy_start = dt.replace(year=dt.year - 1, month=4, day=1)
	fy_start_str = fy_start.strftime("%Y-%m-%d")
	fy_days = max((dt - fy_start).days + 1, 1)

	filters = [
		"COALESCE(schedule, '') != ''",
		"""(
			schedule LIKE %s
			OR schedule LIKE %s
			OR schedule LIKE %s
			OR schedule LIKE %s
			OR schedule = %s
			OR schedule = %s
		)""",
		"report_date BETWEEN %s AND %s",
	]
	params = [
		"%Schedule 3%",
		"%Schedule 9%",
		"%Deposit%",
		"%Loans & Advances%",
		"Deposit",
		"Loans & Advances",
		fy_start_str,
		report_date_str,
	]
	if sol_id:
		search_val = sol_id.strip()
		if search_val.isdigit():
			exact_sols = {search_val, search_val.lstrip("0"), search_val.zfill(4), search_val.zfill(5), search_val.zfill(6)}
			placeholders = ", ".join(["%s"] * len(exact_sols))
			filters.append(f"sol_id IN ({placeholders})")
			params.extend(list(exact_sols))
		else:
			matched_branches = frappe.db.sql(
				"""
				SELECT DISTINCT name, sol_id
				FROM `tabSahayog Branch`
				WHERE name LIKE %s OR sol_id LIKE %s OR branch LIKE %s
				""",
				(f"%{search_val}%", f"%{search_val}%", f"%{search_val}%"),
				as_dict=True,
			)
			matching_sols = set()
			for b in matched_branches:
				if b.name:
					matching_sols.add(str(b.name))
					matching_sols.add(str(b.name).lstrip("0"))
				if b.sol_id:
					matching_sols.add(str(b.sol_id))
					matching_sols.add(str(b.sol_id).lstrip("0"))

			search_conditions = []
			if matching_sols:
				placeholders = ", ".join(["%s"] * len(matching_sols))
				search_conditions.append(f"sol_id IN ({placeholders})")
				params.extend(list(matching_sols))
			search_conditions.append("sub_schedule LIKE %s")
			params.append(f"%{search_val}%")
			search_conditions.append("schedule LIKE %s")
			params.append(f"%{search_val}%")

			filters.append(f"({' OR '.join(search_conditions)})")

	# Parse zones if provided
	zone_list = []
	if zones:
		if isinstance(zones, str):
			try:
				parsed = json.loads(zones)
				if isinstance(parsed, list):
					zone_list = [z for z in parsed if z and str(z).lower() != "all"]
				elif parsed and str(parsed).lower() != "all":
					zone_list = [str(parsed)]
			except Exception:
				zone_list = [z.strip() for z in zones.split(",") if z.strip() and z.strip().lower() != "all"]
		elif isinstance(zones, (list, tuple)):
			zone_list = [z for z in zones if z and str(z).lower() != "all"]

	if zone_list:
		branches = frappe.db.sql(
			"""
			SELECT DISTINCT name, sol_id
			FROM `tabSahayog Branch`
			WHERE zone IN ({placeholders})
			""".format(placeholders=", ".join(["%s"] * len(zone_list))),
			tuple(zone_list),
			as_dict=True,
		)
		matching_sols = set()
		for b in branches:
			if b.name:
				matching_sols.add(str(b.name))
				matching_sols.add(str(b.name).lstrip("0"))
			if b.sol_id:
				matching_sols.add(str(b.sol_id))
				matching_sols.add(str(b.sol_id).lstrip("0"))
		if matching_sols:
			placeholders = ", ".join(["%s"] * len(matching_sols))
			filters.append(f"sol_id IN ({placeholders})")
			params.extend(list(matching_sols))
		else:
			filters.append("1 = 0")

	# Apply user report permissions if restricted
	try:
		from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import (
			get_user_report_permissions,
			get_permitted_sol_ids_for_user,
		)
		user = frappe.session.user
		perms = get_user_report_permissions(user)
		if perms.get("is_restricted"):
			permitted_sols = get_permitted_sol_ids_for_user(perms)
			if permitted_sols is not None:
				if not permitted_sols:
					filters.append("1 = 0")
				else:
					placeholders = ", ".join(["%s"] * len(permitted_sols))
					filters.append(f"sol_id IN ({placeholders})")
					params.extend(permitted_sols)
	except Exception:
		pass

	rows = frappe.db.sql(
		"""
		SELECT schedule, sub_schedule,
		       SUM(CASE WHEN report_date = %s THEN balance ELSE 0 END) AS eop_balance,
		       SUM(CASE WHEN report_date >= %s THEN balance ELSE 0 END) AS monthly_mtd_balance,
		       SUM(balance) AS yearly_balance
		FROM `tabProfit and Loss Report`
		WHERE {conditions}
		GROUP BY schedule, sub_schedule
		""".format(conditions=" AND ".join(filters)),
		tuple([report_date_str, month_start_str] + params),
		as_dict=True,
	)

	import re

	def sched_num(s):
		m = re.search(r"Schedule\s*(\d+)", s or "")
		if m:
			return int(m.group(1))
		schedule_key = (s or "").strip().upper()
		if schedule_key == "DEPOSIT":
			return 3
		if schedule_key in ("LOANS & ADVANCES", "LOANS AND ADVANCES"):
			return 9
		return None

	schedules = {}
	for r in rows:
		num = sched_num(r.schedule)
		if num not in (3, 9):
			continue
		eop = flt(r.eop_balance)
		mtd = flt(r.monthly_mtd_balance)
		avg = mtd / days_count if days_count else 0.0
		yearly_avg = flt(r.yearly_balance) / fy_days

		schedules.setdefault(
			num,
			{"schedule": r.schedule.strip(), "schedule_number": num, "sub_schedules": []},
		)["sub_schedules"].append(
			{
				"sub_schedule": (r.sub_schedule or "").strip() or "-",
				"total_balance": eop,
				"avg_balance": avg,
				"yearly_avg_balance": yearly_avg,
			}
		)

	# Balance Sheet Deposit schedule Collection: map matching GL Wise CH Report products to Deposit sub-schedules.
	if 3 in schedules:
		collection_result = _get_fd_dd_collection_by_sol(report_date_str, sol_id=sol_id, zones=zones)
		product_collection = collection_result.get("products", {})
		deposit_entry = schedules[3]
		deposit_total = 0.0
		product_keys_by_sub_serial = {
			# "1" Current Deposit and "2" Saving Deposit intentionally
			# have no collection mapping: their Collection is always 0.
			"3": ("FD",),                                    # Fixed Deposit
			"4": ("DAM",),                                   # Dam Duppat Deposit
			"5": ("MIS",),                                   # Monthly Income Scheme / MIS
			"6": ("SMBG",),                                  # Sahayog Mahila Bachat Gat
			"7": ("RD",),                                    # Recurring Deposit
			"8": ("DD",),                                    # Daily Deposit Scheme
			"9": ("JLL RD",),                                # Joint Liability Recurring Deposit
		}
		for sub in deposit_entry["sub_schedules"]:
			sub_label = (sub.get("sub_schedule") or "").strip()
			m = re.match(r"^(\d+)", sub_label)
			sub_serial = m.group(1) if m else ""
			if sub_serial in ("1", "2"):
				# 1. Current Deposit / 2. Saving Deposit: Collection is 0 only.
				sub["collection"] = 0.0
				continue
			product_keys = product_keys_by_sub_serial.get(sub_serial, ())
			if product_keys:
				sub_collection = sum(flt(product_collection.get(product, 0.0)) for product in product_keys)
				sub["collection"] = sub_collection
				deposit_total += sub_collection
		deposit_entry["collection"] = deposit_total

	def _natural_sub_schedule_key(value):
		# Sort numbered sub-schedules as 1,2,...,10 (not lexicographic 1,10,2).
		parts = re.split(r"(\d+)", (value or "").strip())
		key = []
		for part in parts:
			if part.isdigit():
				key.append((0, int(part), ""))
			else:
				key.append((1, 0, part.lower()))
		return key

	result = []
	for num in [3, 9]:
		if num in schedules:
			entry = schedules[num]
			entry["sub_schedules"].sort(key=lambda x: _natural_sub_schedule_key(x.get("sub_schedule")))
			entry["total_balance"] = sum(s["total_balance"] for s in entry["sub_schedules"])
			entry["avg_balance"] = sum(s["avg_balance"] for s in entry["sub_schedules"])
			entry["yearly_avg_balance"] = sum(s["yearly_avg_balance"] for s in entry["sub_schedules"])
			result.append(entry)
	if _cache_key:
		try:
			frappe.cache().set_value(_cache_key, result, expires_in_sec=300)
		except Exception:
			pass
	return result
