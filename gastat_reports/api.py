# Copyright (c) 2026, GASTAT and contributors
# For license information, please see license.txt

"""Server-side APIs for the GASTAT reports application."""

import json

import frappe
from frappe import _
from frappe.utils import flt, now_datetime, cint

from gastat_reports.utils import get_month_number, month_range, get_month_name_ar, MONTHS_EN


# ----------------------------------------------------------------------------
# Settings / helpers
# ----------------------------------------------------------------------------

def get_settings():
	return frappe.get_single("GASTAT Settings")


def get_price_columns():
	"""Map price source option -> (Item field, SO aggregation flag)."""
	return {
		"Standard Selling Rate": "standard_rate",
		"Valuation Rate": "valuation_rate",
		"Last Purchase Rate": "last_purchase_rate",
	}


def get_salary_column():
	"""Map the settings option to the Salary Slip field used for the salary total.

	"Total Earnings" resolves to the `custom_total` custom field (salary before any
	deduction); if that is empty for a slip the report falls back to `total_earnings`.
	"""
	return {
		"Net Pay": "net_pay",
		"Gross Pay": "gross_pay",
		"Total Earnings": "custom_total",
	}.get(frappe.get_single("GASTAT Settings").salary_component_for_total, "net_pay")


def _standardize_params(args):
	"""Normalize month/year/company from whitelist kwargs (json or dict)."""
	company = args.get("company")
	month = args.get("month", 0)
	year = cint(args.get("year", 0))

	settings = get_settings()
	if not company:
		company = settings.company

	if year == 0:
		year = now_datetime().year
	month_no = get_month_number(month if month else now_datetime().month)

	# resolve currency with fallback to company default
	currency = settings.default_currency
	if not currency:
		currency = frappe.db.get_value("Company", company, "default_currency")

	return company, month_no, year, currency, settings


def _format_number(value, currency=None):
	if currency:
		return f"{flt(value):,.2f} {currency}"
	return f"{flt(value):,.2f}"


def get_company_options(transaction_tables=None):
	"""De-duplicated list of companies for the report filter dropdowns.

	Order: the company configured in GASTAT Settings (always first / default),
	then companies with submitted transactional data, then every company
	defined in the Company master. Guarantees a non-empty list on a fresh site
	as long as a settings company or a Company record exists.
	"""
	settings_company = frappe.db.get_single_value("GASTAT Settings", "company") or ""
	seen = set()
	ordered = []

	def add(company):
		company = (company or "").strip()
		if company and company not in seen:
			seen.add(company)
			ordered.append(company)

	add(settings_company)

	for table in transaction_tables or ["Sales Order"]:
		for (company,) in frappe.db.sql(
			f"SELECT DISTINCT company FROM `tab{table}` WHERE docstatus = 1 ORDER BY company",
			as_list=True,
		):
			add(company)

	for (company,) in frappe.db.sql(
		"SELECT name FROM `tabCompany` ORDER BY `tabCompany`.name", as_list=True
	):
		add(company)

	return [[company] for company in ordered]


def _log_report(report_type, month_no, year, company, file_url):
	"""Create an audit log entry for a generated report."""
	month_name = MONTHS_EN[month_no - 1]
	doc = frappe.get_doc(
		{
			"doctype": "GASTAT Monthly Report Log",
			"report_type": report_type,
			"month": month_name,
			"year": year,
			"company": company,
			"generated_by": frappe.session.user,
			"generated_on": now_datetime(),
			"file_url": file_url or "",
		}
	)
	doc.insert(ignore_permissions=True, ignore_mandatory=True)
	return doc.name


# ----------------------------------------------------------------------------
# Report 1: Industrial Production Survey (from Sales Orders)
# ----------------------------------------------------------------------------

def _inclusion_rules(settings):
	included_groups = set(r.item_group for r in settings.production_item_groups if r.is_included)
	included_items = set(r.item_code for r in settings.production_items if r.is_included)
	hs_map = {r.item_code: r.custom_hs_code for r in settings.production_items if r.custom_hs_code}
	return included_groups, included_items, hs_map


def _item_passes(item_group, item_code, included_groups, included_items):
	"""An item passes if it satisfies active group and item constraints."""
	group_ok = (not included_groups) or (item_group in included_groups)
	item_ok = (not included_items) or (item_code in included_items)
	return group_ok and item_ok


@frappe.whitelist()
def get_production_report(company=None, month=0, year=0):
	company, month_no, year, currency, settings = _standardize_params(
		{"company": company, "month": month, "year": year}
	)
	if not company:
		frappe.throw(_("Please select a company."))

	start_date, end_date = month_range(month_no, year)
	included_groups, included_items, hs_map = _inclusion_rules(settings)
	price_source = settings.production_price_source or "Standard Selling Rate"
	source = settings.production_source or "Sales Orders"

	# Pick the source document (Sales Order / Sales Invoice) for production data.
	if source == "Sales Invoices":
		doc_table = "`tabSales Invoice`"
		item_table = "`tabSales Invoice Item`"
		date_col = "posting_date"
	else:
		source = "Sales Orders"
		doc_table = "`tabSales Order`"
		item_table = "`tabSales Order Item`"
		date_col = "transaction_date"

	# Returns (credit notes) only exist for Sales Invoices; keep them off the item
	# rows and report them separately as a deduction line.
	returns_filter = "AND so.is_return = 0" if source == "Sales Invoices" else ""

	# Fetch submitted items of the selected source document within the period.
	so_items = frappe.db.sql(
		f"""
		SELECT
			soi.item_code,
			soi.item_name,
			soi.item_group,
			soi.uom,
			SUM(soi.qty) AS total_qty,
			SUM(soi.base_net_amount) AS total_amount,
			SUM(soi.base_rate * soi.qty) AS rate_x_qty
		FROM {item_table} AS soi
		INNER JOIN {doc_table} AS so ON so.name = soi.parent
		WHERE so.docstatus = 1
			{returns_filter}
			AND so.{date_col} BETWEEN %(start)s AND %(end)s
			AND so.company = %(company)s
		GROUP BY soi.item_code, soi.item_name, soi.item_group, soi.uom
		ORDER BY total_amount DESC
		""",
		{"start": start_date, "end": end_date, "company": company},
		as_dict=True,
	)

	# Item-level detail (standard / valuation / last purchase rate)
	item_codes = [r.item_code for r in so_items]
	item_meta = {}
	if item_codes:
		price_field = get_price_columns().get(price_source)
		select = "name, item_name"
		if price_field:
			select += f", {price_field} AS price"
		rows = frappe.db.sql(
			f"SELECT {select} FROM `tabItem` WHERE name IN %(codes)s",
			{"codes": item_codes},
			as_dict=True,
		)
		item_meta = {r["name"]: r for r in rows}

	# Aggregate returned sales invoice items (credit notes) as a single deduction,
	# respecting the same inclusion rules as the item rows.
	returns_qty = 0.0
	returns_value = 0.0
	if source == "Sales Invoices":
		ret_rows = frappe.db.sql(
			f"""
			SELECT
				soi.item_code,
				soi.item_group,
				SUM(soi.qty) AS ret_qty,
				SUM(soi.base_net_amount) AS ret_amount
			FROM `tabSales Invoice Item` AS soi
			INNER JOIN `tabSales Invoice` AS so ON so.name = soi.parent
			WHERE so.docstatus = 1
				AND so.is_return = 1
				AND so.posting_date BETWEEN %(start)s AND %(end)s
				AND so.company = %(company)s
			GROUP BY soi.item_code, soi.item_group
			""",
			{"start": start_date, "end": end_date, "company": company},
			as_dict=True,
		)
		for rr in ret_rows:
			if _item_passes(rr.item_group, rr.item_code, included_groups, included_items):
				returns_qty += flt(rr.ret_qty)
				returns_value += flt(rr.ret_amount)

	rows = []
	grand_qty = 0.0
	grand_value = 0.0
	for r in so_items:
		if not _item_passes(r.item_group, r.item_code, included_groups, included_items):
			continue
		meta = item_meta.get(r.item_code, {})

		if price_source == "Sales Order Rate":
			total_value = flt(r.total_amount)
			unit_price = total_value / flt(r.total_qty) if flt(r.total_qty) else 0
		elif meta.get("price") is not None:
			unit_price = flt(meta.get("price"))
			total_value = flt(r.total_qty) * unit_price
		else:
			unit_price = 0
			total_value = 0
		grand_qty += flt(r.total_qty)
		grand_value += flt(total_value)

		rows.append(
			{
				"item_code": r.item_code,
				"item_name": r.item_name or meta.get("item_name") or r.item_code,
				"item_group": r.item_group,
				"hs_code": hs_map.get(r.item_code, ""),
				"uom": r.uom,
				"qty": flt(r.total_qty),
				"unit_price": flt(unit_price),
				"total_value": flt(total_value),
			}
		)

	# Sort by total value descending and add row numbers
	rows.sort(key=lambda x: (x["total_value"], x["qty"]), reverse=True)
	for i, r in enumerate(rows, start=1):
		r["sr"] = i

	net_qty = flt(grand_qty) + flt(returns_qty)
	net_value = flt(grand_value) + flt(returns_value)

	summary = {
		"total_items": len(rows),
		"total_qty": flt(net_qty),
		"avg_unit_price": flt(net_value) / flt(net_qty) if flt(net_qty) else 0,
		"total_value": flt(net_value),
		"gross_value": flt(grand_value),
		"returns_value": flt(returns_value),
		"returns_qty": flt(returns_qty),
		"currency": currency,

		"price_source": price_source,
		"production_source": source,
		"month": month_no,
		"month_name_ar": get_month_name_ar(month_no, year),
		"year": year,
		"company": company,
		"company_name": frappe.db.get_value("Company", company, "company_name") or company,
		"start_date": start_date,
		"end_date": end_date,
		"generated_on": now_datetime(),
	}

	chart = {
		"labels": [f"{r['item_code']} - {r['item_name']}"[:40] for r in rows[:12]],
		"values": [r["total_value"] for r in rows[:12]],
	}

	return {"rows": rows, "summary": summary, "chart": chart}


def get_available_items_options():
	"""Item groups and items available for the production inclusion config."""
	groups = frappe.db.sql(
		"""
		SELECT item_group, COUNT(*) AS item_count
		FROM `tabItem` GROUP BY item_group ORDER BY item_group
		""",
		as_dict=True,
	)
	items = frappe.db.sql(
		"SELECT name, item_name, item_group FROM `tabItem` ORDER BY item_group, name",
		as_dict=True,
	)
	return {"groups": groups, "items": items}


@frappe.whitelist()
def get_production_config_options():
	return get_available_items_options()


# ----------------------------------------------------------------------------
# Report 2: Employee Statistics
# ----------------------------------------------------------------------------

@frappe.whitelist()
def get_employee_statistics(company=None, month=0, year=0, sort_by=None, sort_order=None):
	company, month_no, year, currency, settings = _standardize_params(
		{"company": company, "month": month, "year": year}
	)
	if not company:
		frappe.throw(_("Please select a company."))

	start_date, end_date = month_range(month_no, year)
	salary_col = get_salary_column()

	if salary_col == "custom_total":
		salary_expr = "COALESCE(ss.custom_total, ss.total_earnings, 0)"
	else:
		salary_expr = f"ss.{salary_col}"

	# Driver is the Salary Slip table (submitted slips in the period), joined to the
	# Employee master for nationality / gender / id. This makes the employee count
	# follow the payroll of the selected month instead of the static employee list.
	slips = frappe.db.sql(
		"""
		SELECT
			ss.name AS slip_name,
			ss.employee,
			ss.employee_name,
			ss.posting_date,
			emp.gender,
			emp.custom_nationality,
			emp.custom_id_number,
			COALESCE(ss.designation, emp.designation, '') AS designation,
			ss.company,
			COALESCE(ss.payment_days, 0) AS payment_days,
			COALESCE(ss.custom_payable_days, 0) AS payable_days,
			COALESCE(ss.total_working_days, 0) AS working_days,
			COALESCE(ss.custom_base, 0) AS basic,
			COALESCE(ss.custom_housing, 0) AS housing,
			COALESCE(ss.custom_transportation, 0) AS transportation,
			COALESCE(ss.custom_variable, 0) AS allowances,
			COALESCE(ss.net_pay, 0) AS total_transferred,
			{salary_expr} AS month_salary
		FROM `tabSalary Slip` AS ss
		LEFT JOIN `tabEmployee` AS emp ON emp.name = ss.employee
		WHERE ss.docstatus = 1
			AND ss.company = %(company)s
			AND ss.start_date BETWEEN %(start)s AND %(end)s
		ORDER BY ss.employee, ss.posting_date DESC
		""".format(salary_expr=salary_expr),
		{"company": company, "start": start_date, "end": end_date},
		as_dict=True,
	)

	# Aggregate the earnings detail of the same slips so the salary breakdown can
	# be rebuilt when the custom breakdown fields are empty. Components are grouped
	# by their Arabic keyword; the residual (everything else) is the allowances.
	detail_rows = frappe.db.sql(
		"""
		SELECT
			sd.parent,
			SUM(sd.amount) AS sum_amount,
			SUM(CASE WHEN sd.salary_component LIKE '%%اساسي%%' THEN sd.amount ELSE 0 END) AS basic,
			SUM(CASE WHEN sd.salary_component LIKE '%%سكن%%' THEN sd.amount ELSE 0 END) AS housing,
			SUM(CASE WHEN sd.salary_component LIKE '%%مواصلات%%' THEN sd.amount ELSE 0 END) AS transportation
		FROM `tabSalary Detail` AS sd
		INNER JOIN `tabSalary Slip` AS ss ON ss.name = sd.parent
		WHERE ss.docstatus = 1
			AND ss.company = %(company)s
			AND ss.start_date BETWEEN %(start)s AND %(end)s
			AND sd.parentfield = 'earnings'
		GROUP BY sd.parent
		""",
		{"company": company, "start": start_date, "end": end_date},
		as_dict=True,
	)
	detail_map = {}
	for dr in detail_rows:
		detail_map[dr["parent"]] = {
			"sum": flt(dr["sum_amount"]),
			"basic": flt(dr["basic"]),
			"housing": flt(dr["housing"]),
			"transportation": flt(dr["transportation"]),
		}

	# Keep the latest slip per employee
	seen = {}
	ordered = []
	for s in slips:
		if s.employee not in seen:
			seen[s.employee] = True
			ordered.append(s)

	saudi_rows = []
	nonsaudi_rows = []
	stats = {
		"saudi_male": 0,
		"saudi_female": 0,
		"nonsaudi_male": 0,
		"nonsaudi_female": 0,
		"saudi_salaries": 0.0,
		"nonsaudi_salaries": 0.0,
		"saudi_male_salaries": 0.0,
		"saudi_female_salaries": 0.0,
		"nonsaudi_male_salaries": 0.0,
		"nonsaudi_female_salaries": 0.0,
		"total_basic": 0.0,
		"total_housing": 0.0,
		"total_transportation": 0.0,
		"total_allowances": 0.0,
		"total_transferred": 0.0,
	}

	for s in ordered:
		nationality = (s.custom_nationality or "").strip()
		is_saudi = "السعودية" in nationality or "سعود" in nationality or nationality.lower() in ("saudi", "saudi arabia")
		gender = (s.gender or "").strip()
		monthly_salary = flt(s.month_salary)

		basic = flt(s.basic)
		housing = flt(s.housing)
		transportation = flt(s.transportation)
		allowances = flt(s.allowances)

		# If the custom breakdown fields are empty, rebuild the breakdown from the
		# earnings detail of the same slip, scaled to the report's total salary so the
		# component columns always reconcile with اجمالي الراتب.
		if not (basic or housing or transportation or allowances):
			det = detail_map.get(s.slip_name)
			if det and flt(det["sum"]) > 0:
				scale = monthly_salary / flt(det["sum"]) if monthly_salary else 1.0
				basic = flt(det["basic"]) * scale
				housing = flt(det["housing"]) * scale
				transportation = flt(det["transportation"]) * scale
				residual = flt(det["sum"]) - flt(det["basic"]) - flt(det["housing"]) - flt(det["transportation"])
				allowances = max(residual, 0) * scale

		# Work days: prefer payment_days, then the custom payable days, then working days.
		payment_days = flt(s.payment_days) or flt(s.payable_days) or flt(s.working_days)

		stats["total_basic"] += basic
		stats["total_housing"] += housing
		stats["total_transportation"] += transportation
		stats["total_allowances"] += allowances
		stats["total_transferred"] += flt(s.total_transferred)

		row = {
			"employee": s.employee,
			"employee_name": s.employee_name or s.employee,
			"national_id": s.custom_id_number or "",
			"nationality": nationality,
			"gender": gender,
			"gender_ar": "أنثى" if gender == "Female" else "ذكر",
			"category": "سعودي" if is_saudi else "غير سعودي",
			"designation": s.designation or "",
			"company": s.company or "",
			"payment_days": payment_days,
			"basic": basic,
			"housing": housing,
			"transportation": transportation,
			"allowances": allowances,
			"monthly_salary": monthly_salary,
			"total_transferred": flt(s.total_transferred),
		}

		# Bucket by nationality (saudi / nonsaudi) x gender (male / female);
		# anything that is not explicitly Female is counted as male.
		nat_key = "saudi" if is_saudi else "nonsaudi"
		gen_key = "female" if gender == "Female" else "male"
		(saudi_rows if is_saudi else nonsaudi_rows).append(row)
		stats[f"{nat_key}_salaries"] += monthly_salary
		stats[f"{nat_key}_{gen_key}"] += 1
		stats[f"{nat_key}_{gen_key}_salaries"] += monthly_salary

	saudi_rows.sort(key=lambda x: (x["employee"] or "") or "")
	nonsaudi_rows.sort(key=lambda x: (x["employee"] or "") or "")
	total_rows = saudi_rows + nonsaudi_rows

	# Apply the requested sort; default to رقم الموظف (employee) ascending.
	_sort_employee_rows(total_rows, sort_by=sort_by, sort_order=sort_order)

	total_employees = stats["saudi_male"] + stats["saudi_female"] + stats["nonsaudi_male"] + stats["nonsaudi_female"]
	total_salaries = stats["saudi_salaries"] + stats["nonsaudi_salaries"]

	saudi_total = stats["saudi_male"] + stats["saudi_female"]
	nonsaudi_total = stats["nonsaudi_male"] + stats["nonsaudi_female"]
	saudi_pct = round(flt(saudi_total) * 100 / total_employees, 1) if total_employees else 0
	nonsaudi_pct = round(flt(nonsaudi_total) * 100 / total_employees, 1) if total_employees else 0

	def _avg(amount, count):
		return round(flt(amount) / count, 2) if count else 0.0

	male_total = stats["saudi_male"] + stats["nonsaudi_male"]
	female_total = stats["saudi_female"] + stats["nonsaudi_female"]
	male_salaries = stats["saudi_male_salaries"] + stats["nonsaudi_male_salaries"]
	female_salaries = stats["saudi_female_salaries"] + stats["nonsaudi_female_salaries"]
	saudi_salary_pct = round(flt(stats["saudi_salaries"]) * 100 / total_salaries, 1) if total_salaries else 0

	summary = {
		"saudi_male": stats["saudi_male"],
		"saudi_female": stats["saudi_female"],
		"nonsaudi_male": stats["nonsaudi_male"],
		"nonsaudi_female": stats["nonsaudi_female"],
		"saudi_total": saudi_total,
		"nonsaudi_total": nonsaudi_total,
		"saudi_pct": saudi_pct,
		"nonsaudi_pct": nonsaudi_pct,
		"total_employees": total_employees,
		"saudi_salaries": stats["saudi_salaries"],
		"nonsaudi_salaries": stats["nonsaudi_salaries"],
		"total_salaries": total_salaries,
		# Wages by nationality x gender
		"saudi_male_salaries": stats["saudi_male_salaries"],
		"saudi_female_salaries": stats["saudi_female_salaries"],
		"nonsaudi_male_salaries": stats["nonsaudi_male_salaries"],
		"nonsaudi_female_salaries": stats["nonsaudi_female_salaries"],
		"male_total": male_total,
		"female_total": female_total,
		"male_salaries": male_salaries,
		"female_salaries": female_salaries,
		"saudi_salary_pct": saudi_salary_pct,
		# Average wage per employee
		"avg_salary": _avg(total_salaries, total_employees),
		"saudi_avg_salary": _avg(stats["saudi_salaries"], saudi_total),
		"nonsaudi_avg_salary": _avg(stats["nonsaudi_salaries"], nonsaudi_total),
		"saudi_male_avg_salary": _avg(stats["saudi_male_salaries"], stats["saudi_male"]),
		"saudi_female_avg_salary": _avg(stats["saudi_female_salaries"], stats["saudi_female"]),
		"total_basic": stats["total_basic"],
		"total_housing": stats["total_housing"],
		"total_transportation": stats["total_transportation"],
		"total_allowances": stats["total_allowances"],
		"total_transferred": stats["total_transferred"],
		"salary_col": settings.salary_component_for_total,
		"currency": currency,
		"month": month_no,
		"month_name_ar": get_month_name_ar(month_no, year),
		"year": year,
		"company": company,
		"company_name": frappe.db.get_value("Company", company, "company_name") or company,
		"start_date": start_date,
		"end_date": end_date,
		"generated_on": now_datetime(),
	}

	charts = {
		"saudi_vs_nonsaudi": {
			"labels": ["سعودي", "غير سعودي"],
			"values": [saudi_total, nonsaudi_total],
			"colors": ["#0f766e", "#64748b"],
		},
		"male_vs_female": {
			"labels": ["ذكور", "إناث"],
			"values": [male_total, female_total],
			"colors": ["#2563eb", "#ec4899"],
		},
		# Grouped bars: wages per nationality, split by gender.
		"salary_by_gender": {
			"labels": ["سعودي", "غير سعودي"],
			"datasets": [
				{"name": "ذكور", "values": [stats["saudi_male_salaries"], stats["nonsaudi_male_salaries"]]},
				{"name": "إناث", "values": [stats["saudi_female_salaries"], stats["nonsaudi_female_salaries"]]},
			],
			"colors": ["#2563eb", "#ec4899"],
		},
		"salary_by_category": {
			"labels": ["سعودي", "غير سعودي"],
			"values": [stats["saudi_salaries"], stats["nonsaudi_salaries"]],
			"colors": ["#0f766e", "#64748b"],
		},
	}

	return {
		"saudi_rows": saudi_rows,
		"nonsaudi_rows": nonsaudi_rows,
		"total_rows": total_rows,
		"summary": summary,
		"charts": charts,
	}


def _employees_signature_block(settings):
	blocks = {}
	name = settings.authorized_signatory_name or ""
	title = settings.authorized_signatory_title or ""
	blocks["name"] = name
	blocks["title"] = title
	signature_cell = ""
	if name:
		lines = [_(f"Authorized Signatory: {name}")]
		if title:
			lines.append(_(f"Title: {title}"))
		signature_cell = "<br/>".join(lines)
	blocks["cell"] = signature_cell
	return blocks


# ----------------------------------------------------------------------------
# Export wrappers (page JS calls gastat_reports.api.<method>)
# ----------------------------------------------------------------------------

# Keys that can be used for sorting the employee detail rows + numeric fields.
EMPLOYEE_SORTABLE_KEYS = {
	"employee", "national_id", "employee_name", "nationality", "gender_ar",
	"designation", "company", "payment_days", "basic", "housing", "transportation", "allowances",
	"monthly_salary", "total_transferred",
}
EMPLOYEE_NUMERIC_SORT = {
	"payment_days", "basic", "housing", "transportation", "allowances",
	"monthly_salary", "total_transferred",
}


def _sort_employee_rows(rows, sort_by=None, sort_order=None):
	"""Sort employee rows by a column key in-place (default رقم الموظف)."""
	key = sort_by if sort_by in EMPLOYEE_SORTABLE_KEYS else "employee"
	reverse = str(sort_order or "").lower() in ("desc", "descending", "1", "true")
	if key in EMPLOYEE_NUMERIC_SORT:
		rows.sort(key=lambda x: flt(x.get(key)), reverse=reverse)
	else:
		rows.sort(key=lambda x: (x.get(key) or "").lower(), reverse=reverse)
	return rows

@frappe.whitelist()
def export_production_pdf(company=None, month=0, year=0, **kwargs):
	from gastat_reports.print_report import export_production_pdf as _impl
	return _impl(company=company, month=month, year=year, **kwargs)


@frappe.whitelist()
def export_production_excel(company=None, month=0, year=0, **kwargs):
	from gastat_reports.print_report import export_production_excel as _impl
	return _impl(company=company, month=month, year=year, **kwargs)


@frappe.whitelist()
def export_employee_pdf(company=None, month=0, year=0, **kwargs):
	from gastat_reports.print_report import export_employee_pdf as _impl
	return _impl(company=company, month=month, year=year, **kwargs)


@frappe.whitelist()
def export_employee_excel(company=None, month=0, year=0, **kwargs):
	from gastat_reports.print_report import export_employee_excel as _impl
	return _impl(company=company, month=month, year=year, **kwargs)
