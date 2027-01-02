# Copyright (c) 2027, atul and contributors
# For license information, please see license.txt

import os

import frappe
from frappe.model.document import Document
from frappe.utils import nowdate


class DJFMContest(Document):
	def autoname(self):
		date = self.date or nowdate()
		file_name = os.path.basename(self.contest_file or "contest-file")
		self.name = f"{date} - {file_name}"


@frappe.whitelist(allow_guest=True)
def get_latest_djfm_contest_data():
	"""Return latest DJFM Contest file data as {sheet_name: {headers, rows}}."""
	name = frappe.db.get_value("DJFM Contest", {}, "name", order_by="date desc, creation desc")
	if not name:
		return {"name": None, "date": None, "file_url": None, "sheets": {}}

	doc = frappe.get_doc("DJFM Contest", name)
	file_url = doc.contest_file
	if not file_url:
		return {"name": doc.name, "date": doc.date, "file_url": None, "sheets": {}}

	file_doc = frappe.get_all(
		"File",
		filters={"file_url": file_url, "attached_to_doctype": "DJFM Contest", "attached_to_name": doc.name},
		fields=["name", "file_url", "is_private"],
		limit=1,
	)
	if not file_doc:
		file_doc = frappe.get_all("File", filters={"file_url": file_url}, fields=["name", "file_url", "is_private"], limit=1)
	if not file_doc:
		return {"name": doc.name, "date": doc.date, "file_url": file_url, "sheets": {}}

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
		sheets[sheet_name] = {"headers": header, "rows": rows}

	return {"name": doc.name, "date": str(doc.date) if doc.date else None, "file_url": file_url, "sheets": sheets}

@frappe.whitelist()
def save_djfm_contest_record(contest_file, date=None):
	"""Create a DJFM Contest record for an uploaded file."""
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
	from frappe.utils.file_manager import save_file

	uploaded = frappe.request.files.get("file")
	if not uploaded:
		frappe.throw("Please select a file")

	content = uploaded.read()
	if not content:
		frappe.throw("Selected file is empty")

	file_doc = save_file(uploaded.filename, content, "DJFM Contest", None, is_private=1)
	doc = frappe.get_doc({
		"doctype": "DJFM Contest",
		"date": date or nowdate(),
		"contest_file": file_doc.file_url,
	})
	doc.insert(ignore_permissions=True)

	# attach file to the created record
	file_doc.db_set("attached_to_doctype", "DJFM Contest", update_modified=False)
	file_doc.db_set("attached_to_name", doc.name, update_modified=False)

	return {"name": doc.name, "date": str(doc.date) if doc.date else None, "contest_file": doc.contest_file}

