# Copyright (c) 2027, atul and contributors
# For license information, please see license.txt

import os
import re

import frappe
from frappe.model.document import Document
from frappe.utils import nowdate

from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import (
	get_sahayog_branches_cached,
	get_user_report_permissions,
)


class DJFMContest(Document):
	def autoname(self):
		date = self.date or nowdate()
		file_name = os.path.basename(self.contest_file or "contest-file")
		self.name = f"{date} - {file_name}"


def can_import_djfm_contest(user=None):
	"""Return True only for Administrator or users with the MIS Admin role."""
	user = user or frappe.session.user
	if not user or user == "Guest":
		return False
	return user == "Administrator" or "MIS Admin" in frappe.get_roles(user)


def _norm_loc(val):
	return re.sub(r"[\s\-]+", "", str(val or "")).upper()


def _norm_sol(val):
	s = str(val or "").strip()
	if re.fullmatch(r"\d+\.0+", s):
		s = s.split(".", 1)[0]
	return s.lstrip("0") or s


def _filter_sheet_rows_by_permissions(headers, rows, perms):
	"""Filter spreadsheet rows according to Report Preference permissions."""
	if not perms or not perms.get("is_restricted"):
		return rows

	allowed_zones = perms.get("zones", [])
	allowed_regions = perms.get("regions", [])
	allowed_districts = perms.get("districts", [])
	allowed_sols = perms.get("sol_ids", [])
	all_regions = bool(perms.get("all_regions", False))

	has_zones = bool(allowed_zones)
	has_regions = bool(allowed_regions) and not all_regions
	has_districts = bool(allowed_districts)
	has_sols = bool(allowed_sols)

	if not has_zones and not has_regions and not has_districts and not has_sols:
		return rows if all_regions else []

	zn = {_norm_loc(z) for z in allowed_zones if z} if has_zones else set()
	rn = {_norm_loc(r) for r in allowed_regions if r} if has_regions else set()
	dn = {_norm_loc(d) for d in allowed_districts if d} if has_districts else set()
	sn = {_norm_sol(s) for s in allowed_sols if s} if has_sols else set()

	header_map = {str(h or "").strip().lower(): i for i, h in enumerate(headers)}
	zone_idx = header_map.get("zone")
	region_idx = header_map.get("region")
	district_idx = header_map.get("district")
	sol_idx = header_map.get("branch code")
	if sol_idx is None:
		sol_idx = header_map.get("sol id")
	if sol_idx is None:
		sol_idx = header_map.get("sol_id")

	# Build normalized branch lookup only if a required location column is missing from this sheet
	need_branch_lookup = sol_idx is not None and (
		(has_zones and zone_idx is None)
		or (has_regions and region_idx is None)
		or (has_districts and district_idx is None)
	)
	branches_by_sol = {}
	if need_branch_lookup:
		for sid, info in (get_sahayog_branches_cached() or {}).items():
			branches_by_sol[_norm_sol(sid)] = info

	use_zone_district_or = has_zones and has_districts and not has_regions and not has_sols

	filtered = []
	for r in rows:
		def _get_loc(idx, field_key):
			if idx is not None and idx < len(r):
				return _norm_loc(r[idx])
			if need_branch_lookup and sol_idx < len(r):
				return _norm_loc(branches_by_sol.get(_norm_sol(r[sol_idx]), {}).get(field_key))
			return ""

		if use_zone_district_or:
			if _get_loc(zone_idx, "zone") not in zn and _get_loc(district_idx, "district") not in dn:
				continue
		else:
			if has_zones and _get_loc(zone_idx, "zone") not in zn:
				continue
			if has_regions and _get_loc(region_idx, "region") not in rn:
				continue
			if has_districts and _get_loc(district_idx, "district") not in dn:
				continue
			if has_sols:
				sol_val = _norm_sol(r[sol_idx]) if (sol_idx is not None and sol_idx < len(r)) else ""
				if sol_val not in sn:
					continue
		filtered.append(r)

	return filtered


@frappe.whitelist()
def get_latest_djfm_contest_data():
	"""Return latest DJFM Contest file data as {sheet_name: {headers, rows}}, filtered by Report Preference."""
	user = frappe.session.user
	if user == "Guest":
		frappe.throw("Not permitted to view DJFM Contest data", frappe.PermissionError)

	has_doc_read = bool(frappe.has_permission("DJFM Contest", "read"))
	can_import = can_import_djfm_contest(user)
	perms = get_user_report_permissions(user) or {}
	has_report_access = bool(perms.get("has_access"))

	if not has_doc_read and not has_report_access and not can_import:
		frappe.throw("Not permitted to view DJFM Contest data", frappe.PermissionError)

	perms_summary = {
		"is_restricted": bool(perms.get("is_restricted")),
		"zones": perms.get("zones", []),
		"regions": perms.get("regions", []),
		"districts": perms.get("districts", []),
		"sol_ids": perms.get("sol_ids", []),
		"all_regions": bool(perms.get("all_regions", False)),
		"allow_download_report": bool(
			user == "Administrator"
			or perms.get("allow_download_report")
			or frappe.has_permission("DJFM Contest", "export")
		),
	}

	name = frappe.db.get_value("DJFM Contest", {}, "name", order_by="date desc, creation desc")
	if not name:
		return {"name": None, "date": None, "file_url": None, "sheets": {}, "permissions": perms_summary}

	doc = frappe.get_doc("DJFM Contest", name)
	file_url = doc.contest_file
	if not file_url:
		return {"name": doc.name, "date": doc.date, "file_url": None, "sheets": {}, "permissions": perms_summary}

	file_doc = frappe.get_all(
		"File",
		filters={"file_url": file_url, "attached_to_doctype": "DJFM Contest", "attached_to_name": doc.name},
		fields=["name", "file_url", "is_private"],
		limit=1,
	)
	if not file_doc:
		file_doc = frappe.get_all("File", filters={"file_url": file_url}, fields=["name", "file_url", "is_private"], limit=1)
	if not file_doc:
		return {"name": doc.name, "date": doc.date, "file_url": file_url, "sheets": {}, "permissions": perms_summary}

	f = frappe.get_doc("File", file_doc[0].name)
	file_path = f.get_full_path()

	from openpyxl import load_workbook
	from openpyxl.utils import get_column_letter
	import re, math, random

	def _eval_excel_formula(formula, row_cells):
		"""Evaluate simple row-based Excel formulas (IF/IFERROR/AND/OR/MAX/MIN/ROUND/ABS + arithmetic)."""
		if not isinstance(formula, str) or not formula.startswith("="):
			return formula
		expr = formula[1:]
		# broken refs / errors
		for tok, repl in [("#REF!", "None"), ("#DIV/0!", "None"), ("#N/A", "None"), ("#VALUE!", "None"), ("#NAME?", "None")]:
			expr = expr.replace(tok, repl)

		def cell_val(col):
			v = row_cells.get(col.upper(), 0)
			if v is None or v == "":
				return 0
			if isinstance(v, bool):
				return v
			if isinstance(v, (int, float)):
				return v
			if isinstance(v, str):
				s = v.strip()
				if s == "":
					return 0
				try:
					return float(s) if "." in s else int(s)
				except Exception:
					return v
			return v

		def ref_repl(m):
			col = m.group(1).upper()
			v = cell_val(col)
			if isinstance(v, str):
				return repr(v)
			if v is None:
				return "None"
			if isinstance(v, bool):
				return "True" if v else "False"
			return repr(v)

		s2 = re.sub(r'\$?([A-Za-z]+)\$?(\d+)', ref_repl, expr)
		s3 = s2.replace('<>', '!=')
		s3 = s3.replace('<=', '\x01').replace('>=', '\x02').replace('!=', '\x03')
		s3 = s3.replace('=', '==')
		s3 = s3.replace('\x01', '<=').replace('\x02', '>=').replace('\x03', '!=')

		def IF(cond, a, b=0):
			return a if cond else b
		def IFERROR(val, fallback=0):
			if val is None:
				return fallback
			if isinstance(val, float) and (math.isinf(val) or math.isnan(val)):
				return fallback
			return val
		def AND(*args):
			return all(bool(a) for a in args)
		def OR(*args):
			return any(bool(a) for a in args)
		def MAX(*args):
			vals = [a for a in args if a is not None and a != ""]
			return max(vals) if vals else 0
		def MIN(*args):
			vals = [a for a in args if a is not None and a != ""]
			return min(vals) if vals else 0
		def RANDBETWEEN(a, b):
			return random.randint(int(a), int(b))
		def ROUND(v, n=0):
			return round(float(v), int(n))
		def ABS(v):
			return abs(v)

		env = {"IF": IF, "IFERROR": IFERROR, "AND": AND, "OR": OR, "MAX": MAX, "MIN": MIN,
			"RANDBETWEEN": RANDBETWEEN, "ROUND": ROUND, "ABS": ABS, "TRUE": True, "FALSE": False, "None": None}
		try:
			return eval(s3, {"__builtins__": {}}, env)
		except Exception:
			return None

	def _normalize_cell(v):
		if v is None:
			return ""
		if isinstance(v, bool):
			return v
		if isinstance(v, float):
			if math.isnan(v) or math.isinf(v):
				return 0
			if v.is_integer():
				return int(v)
			return round(v, 6)
		if isinstance(v, int):
			return v
		return v

	wb_cached = load_workbook(file_path, read_only=False, data_only=True)
	wb_formulas = load_workbook(file_path, read_only=False, data_only=False)
	sheets = {}
	for sheet_name in wb_formulas.sheetnames:
		ws_f = wb_formulas[sheet_name]
		ws_c = wb_cached[sheet_name] if sheet_name in wb_cached.sheetnames else None
		header = None
		header_row_idx = None
		header_col_count = 0
		for idx, row in enumerate(ws_f.iter_rows(min_row=1, max_row=15), start=1):
			vals = [str(c.value).strip() for c in row if c.value is not None and str(c.value).strip() != ""]
			if any(v in ("Zone", "District", "Branch Code") for v in vals):
				header = [str(c.value).strip() if c.value is not None else "" for c in row]
				while header and header[-1] == "":
					header.pop()
				header_col_count = len(header)
				header_row_idx = idx
				break
		if not header or header_row_idx is None:
			continue
		rows = []
		for row_idx in range(header_row_idx + 1, ws_f.max_row + 1):
			row_f = list(ws_f.iter_rows(min_row=row_idx, max_row=row_idx, min_col=1, max_col=header_col_count))[0]
			# build row cell map by column letter
			row_cells = {}
			for c in row_f:
				col = get_column_letter(c.column)
				v = c.value
				if isinstance(v, str) and v.startswith("="):
					# For volatile random formulas keep cached value (stable/displayed saved value)
					if "RANDBETWEEN" in v.upper() or "#REF!" in v.upper():
						cv = ws_c.cell(row=row_idx, column=c.column).value if ws_c else None
						row_cells[col] = cv
					else:
						res = _eval_excel_formula(v, row_cells)
						# if evaluator couldn't compute, fall back to cached
						if res is None:
							cv = ws_c.cell(row=row_idx, column=c.column).value if ws_c else None
							row_cells[col] = cv if cv is not None else 0
						else:
							row_cells[col] = res
				else:
					row_cells[col] = v
			vals = [row_cells.get(get_column_letter(i + 1)) for i in range(header_col_count)]
			if all(v is None or str(v).strip() == "" for v in vals):
				continue
			rows.append([_normalize_cell(v) for v in vals])
		if perms.get("is_restricted"):
			rows = _filter_sheet_rows_by_permissions(header, rows, perms)
		sheets[sheet_name] = {"headers": header, "rows": rows}

	return {
		"name": doc.name,
		"date": str(doc.date) if doc.date else None,
		"file_url": file_url,
		"sheets": sheets,
		"permissions": perms_summary,
	}

@frappe.whitelist()
def save_djfm_contest_record(contest_file, date=None):
	"""Create a DJFM Contest record for an uploaded file."""
	if not can_import_djfm_contest():
		frappe.throw("Only Administrator or MIS Admin can import DJFM Contest data", frappe.PermissionError)
	if not contest_file:
		frappe.throw("Contest file is required")
	doc = frappe.get_doc({
		"doctype": "DJFM Contest",
		"date": date or nowdate(),
		"contest_file": contest_file,
	})
	doc.insert(ignore_permissions=True)
	return {"name": doc.name, "date": str(doc.date) if doc.date else None, "contest_file": doc.contest_file}


@frappe.whitelist()
def upload_and_save_djfm_contest(date=None):
	"""Upload contest file (multipart) and create DJFM Contest record."""
	if not can_import_djfm_contest():
		frappe.throw("Only Administrator or MIS Admin can import DJFM Contest data", frappe.PermissionError)
	from frappe.utils.file_manager import get_content_hash, save_file

	uploaded = frappe.request.files.get("file")
	if not uploaded:
		frappe.throw("Please select a file")

	content = uploaded.read()
	if not content:
		frappe.throw("Selected file is empty")

	content_hash = get_content_hash(content)
	existing_contest_file = frappe.db.get_value(
		"File",
		{"content_hash": content_hash, "is_private": 1, "attached_to_doctype": "DJFM Contest"},
		"file_url",
	)

	file_doc = None
	if existing_contest_file:
		file_url = existing_contest_file
	else:
		file_doc = save_file(uploaded.filename, content, None, None, is_private=1)
		file_url = file_doc.file_url

	doc = frappe.get_doc({
		"doctype": "DJFM Contest",
		"date": date or nowdate(),
		"contest_file": file_url,
	})
	doc.insert(ignore_permissions=True)

	# Attach newly created file to the record if not already attached during insert
	if file_doc:
		file_doc.reload()
		if not file_doc.attached_to_doctype or not file_doc.attached_to_name:
			file_doc.db_set("attached_to_doctype", "DJFM Contest", update_modified=False)
			file_doc.db_set("attached_to_name", doc.name, update_modified=False)
			file_doc.db_set("attached_to_field", "contest_file", update_modified=False)

	return {"name": doc.name, "date": str(doc.date) if doc.date else None, "contest_file": doc.contest_file}

