frappe.pages["employee-statistics"].on_page_load = function (wrapper) {
	var page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("إحصاءات الموظفين"),
		single_column: true
	});
	$(frappe.render_template("employee_statistics")).appendTo(page.body);
	init_employee_statistics(page, $(page.body));
};

function init_employee_statistics(page, $page) {
	var state = { data: null, last: {} };
	var months = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];

	// One palette for the whole page: nationality = teal / slate, gender = blue / pink.
	var COLORS = { saudi: "#0f766e", nonsaudi: "#64748b", male: "#2563eb", female: "#db2777" };

	var EMPLOYEE_COLUMNS = [
		{ key: "employee", label: "رقم الموظف", type: "text" },
		{ key: "national_id", label: "رقم الهوية", type: "text" },
		{ key: "employee_name", label: "اسم الموظف", type: "text", wrap: true },
		{ key: "nationality", label: "الجنسية", type: "text" },
		{ key: "gender_ar", label: "الجنس", type: "gender" },
		{ key: "designation", label: "المسمى الوظيفي", type: "text", wrap: true },
		{ key: "company", label: "الشركة", type: "text", wrap: true, hidden: true },
		{ key: "payment_days", label: "أيام العمل", type: "num" },
		{ key: "basic", label: "الأساسي", type: "money" },
		{ key: "housing", label: "بدل السكن", type: "money" },
		{ key: "transportation", label: "بدل المواصلات", type: "money" },
		{ key: "allowances", label: "البدلات", type: "money" },
		{ key: "monthly_salary", label: "إجمالي الراتب", type: "money", strong: true },
		{ key: "total_transferred", label: "الراتب المحول", type: "money" }
	];
	var SUMMARY_TOTAL_KEY = {
		basic: "total_basic", housing: "total_housing", transportation: "total_transportation",
		allowances: "total_allowances", monthly_salary: "total_salaries", total_transferred: "total_transferred"
	};
	// The company column repeats the selected filter on every row, so it starts hidden.
	var selectedCols = EMPLOYEE_COLUMNS.filter(function (c) { return !c.hidden; }).map(function (c) { return c.key; });

	var fmt = function (v) { return gastat.formatNumber(v); };
	var count = function (v) { return Number(v || 0).toLocaleString("en-US"); };

	// ---- Column picker + sort ----
	$page.find("#emp-cols").html(EMPLOYEE_COLUMNS.map(function (c) {
		return '<label class="ctl-col"><input type="checkbox" data-key="' + c.key + '"' + (c.hidden ? "" : " checked") + ">" + c.label + "</label>";
	}).join(""));
	$page.find("#emp-cols-toggle").on("click", function (e) {
		e.stopPropagation();
		var wrap = $page.find("#emp-cols-wrap");
		var open = wrap.is(":visible");
		wrap.toggle(!open);
		$page.find("#emp-cols-toggle .ctl-chevron").text(open ? "▾" : "▴");
	});
	$(document).on("click.empcols", function (e) {
		if (!$(e.target).closest("#emp-cols-wrap, #emp-cols-toggle").length) {
			$page.find("#emp-cols-wrap").hide();
			$page.find("#emp-cols-toggle .ctl-chevron").text("▾");
		}
	});
	$page.find("#emp-cols input").on("change", function () {
		selectedCols = $page.find("#emp-cols input:checked").map(function () { return $(this).data("key"); }).get();
		state.last.columns = JSON.stringify(selectedCols);
		if (state.data) { refreshTable(state.data); }
	});
	renderSelect($page.find("#emp-sort"), EMPLOYEE_COLUMNS.map(function (c) { return { value: c.key, label: c.label }; }), "employee");

	function renderSelect($el, items, selected) { $el.empty(); items.forEach(function (it) { $el.append($("<option>").val(it.value).text(it.label)); }); $el.val(selected); }

	var now = new Date();
	var yearOptions = [];
	for (var y = now.getFullYear(); y >= now.getFullYear() - 5; y--) yearOptions.push({ value: y, label: String(y) });
	renderSelect($page.find("#emp-year"), yearOptions, now.getFullYear());
	renderSelect($page.find("#emp-month"), months.map(function (m, i) { return { value: i + 1, label: m }; }), now.getMonth() + 1);
	$page.find("#emp-today-date").text(now.toLocaleDateString("ar-SA", { year: "numeric", month: "long", day: "numeric" }));

	frappe.call({
		method: "gastat_reports.gastat_reports.page.employee_statistics.employee_statistics.get_company_list",
		callback: function (r) {
			var companies = r.message || [];
			renderSelect($page.find("#emp-company"), companies.map(function (c) { return { value: c[0], label: c[0] }; }), companies.length ? companies[0][0] : "");
			if (companies.length) generate();
		}
	});

	function currentParams() {
		return {
			company: $page.find("#emp-company").val(),
			month: $page.find("#emp-month").val(),
			year: $page.find("#emp-year").val(),
			sort_by: $page.find("#emp-sort").val(),
			sort_order: $page.find("#emp-sort-dir").val(),
			columns: JSON.stringify(selectedCols)
		};
	}

	function generate() {
		var params = currentParams();
		if (!params.company) { showError("لم يتم اختيار الشركة."); return; }
		state.last = params;
		showLoading(true);
		$page.find("#emp-pdf, #emp-xls").prop("disabled", true);
		frappe.call({
			method: "gastat_reports.gastat_reports.page.employee_statistics.employee_statistics.get_report",
			args: params,
			callback: function (r) {
				if (r && r.exc) { showError(extractError(r)); showLoading(false); return; }
				var d = gastat.processResponse(r);
				state.data = d;
				render(d);
				$page.find("#emp-pdf, #emp-xls").prop("disabled", false);
				showLoading(false);
			},
			error: function (r) { showError(extractError(r)); showLoading(false); }
		});
	}

	$page.find("#emp-generate").on("click", generate);
	$page.find("#emp-pdf").on("click", function () { doExport("pdf"); });
	$page.find("#emp-xls").on("click", function () { doExport("xls"); });
	$page.find("#emp-sort, #emp-sort-dir").on("change", function () { if (state.data) generate(); });

	function doExport(kind) {
		var p = state.last;
		frappe.call({
			method: kind === "pdf" ? "gastat_reports.api.export_employee_pdf" : "gastat_reports.api.export_employee_excel",
			args: p,
			callback: function (r) {
				if (r && r.exc) { frappe.msgprint({ message: extractError(r), indicator: "red", title: "خطأ" }); return; }
				gastat.download(r.message);
				frappe.show_alert({ message: "تم تصدير التقرير بنجاح", indicator: "green" });
			}
		});
	}

	// ---- Detail table ----
	function refreshTable(d) {
		var s = d.summary;
		var activeCols = EMPLOYEE_COLUMNS.filter(function (c) { return selectedCols.indexOf(c.key) !== -1; });

		var thead = "<th class='rownum'>#</th>" + activeCols.map(function (c) {
			return "<th class='" + (c.type === "money" || c.type === "num" ? "num" : "") + "'>" + c.label + "</th>";
		}).join("");

		var rowsHtml = d.total_rows.map(function (x, i) {
			var cells = "<td class='rownum'>" + (i + 1) + "</td>";
			activeCols.forEach(function (c) {
				var v = x[c.key];
				if (c.type === "money") {
					cells += "<td class='num" + (c.strong ? " strong" : "") + "'>" + fmt(v) + "</td>";
				} else if (c.type === "num") {
					cells += "<td class='num'>" + count(v) + "</td>";
				} else if (c.type === "gender") {
					cells += "<td><span class='emp-gender " + (x.gender === "Female" ? "f" : "m") + "'>" + gastat.esc(v || "-") + "</span></td>";
				} else {
					cells += "<td" + (c.wrap ? " class='wrap'" : "") + ">" + gastat.esc(v || "-") + "</td>";
				}
			});
			return "<tr>" + cells + "</tr>";
		}).join("");

		// Grand total: label spans the row number + every non-numeric column.
		var labelSpan = 1 + activeCols.filter(function (c) { return c.type === "text" || c.type === "gender"; }).length;
		var tail = activeCols.filter(function (c) { return c.type === "num" || c.type === "money"; }).map(function (c) {
			return "<td class='num'>" + (c.type === "money" ? fmt(s[SUMMARY_TOTAL_KEY[c.key]]) : "") + "</td>";
		}).join("");

		$page.find("#emp-count").text(count(s.total_employees) + " موظف");
		$page.find("#emp-table").html(
			"<table class='gastat-table emp-table'><thead><tr>" + thead + "</tr></thead><tbody>" + rowsHtml + "</tbody>" +
			"<tfoot><tr class='total-row'><td colspan='" + labelSpan + "'>الإجمالي الكلي</td>" + tail + "</tr></tfoot></table>"
		);
	}

	function money(v) { return fmt(v) + ' <span class="cur">' + gastat.esc(state.cur) + "</span>"; }

	function render(d) {
		var s = d.summary;
		state.cur = s.currency || "";
		$page.find("#emp-period-label").text(s.month_name_ar + " " + s.year);

		// ---- KPI cards ----
		var cards = [
			{ icon: "users", label: "عدد الموظفين", value: count(s.total_employees),
				sub: "ذكور " + count(s.male_total) + " · إناث " + count(s.female_total) },
			{ icon: "percent", label: "نسبة السعودة", value: s.saudi_pct + "%", bar: s.saudi_pct,
				sub: count(s.saudi_total) + " سعودي من " + count(s.total_employees) },
			{ icon: "currency", label: "إجمالي الأجور", value: money(s.total_salaries),
				sub: "حصة السعوديين " + (s.saudi_salary_pct || 0) + "%" },
			{ icon: "chart", label: "متوسط الأجر", value: money(s.avg_salary),
				sub: "سعودي " + fmt(s.saudi_avg_salary) + " · غير سعودي " + fmt(s.nonsaudi_avg_salary) }
		];
		$page.find("#emp-cards").html(cards.map(function (c) {
			return '<div class="emp-card emp-kpi">' +
				'<div class="emp-kpi-top"><span class="emp-kpi-label">' + c.label + '</span><span class="emp-kpi-icon">' + gastat.icons[c.icon] + "</span></div>" +
				'<div class="emp-kpi-value">' + c.value + "</div>" +
				(c.bar !== undefined ? '<div class="emp-meter"><span style="width:' + Math.min(100, c.bar) + '%"></span></div>' : "") +
				'<div class="emp-kpi-sub">' + c.sub + "</div></div>";
		}).join(""));

		// ---- Nationality panels: counts + wages by gender ----
		function natPanel(title, theme, prefix) {
			var totalCnt = s[prefix + "_total"] || 0;
			var totalWage = s[prefix + "_salaries"] || 0;
			var line = function (gKey, label) {
				var cnt = s[prefix + "_" + gKey] || 0;
				var wage = s[prefix + "_" + gKey + "_salaries"] || 0;
				var share = totalWage ? (wage * 100 / totalWage) : 0;
				return "<tr class='g-" + gKey + "'>" +
					"<td><span class='dot'></span>" + label + "</td>" +
					"<td class='num'>" + count(cnt) + "</td>" +
					"<td class='num strong'>" + fmt(wage) + "</td>" +
					"<td class='num'>" + fmt(cnt ? wage / cnt : 0) + "</td>" +
					"<td class='share'><div class='emp-meter'><span style='width:" + share.toFixed(1) + "%'></span></div><small>" + share.toFixed(1) + "%</small></td>" +
					"</tr>";
			};
			return '<div class="emp-card emp-nat ' + theme + '">' +
				'<div class="emp-nat-head"><h3><span class="swatch"></span>' + title + '</h3><span class="emp-pill">' + count(totalCnt) + " موظف</span></div>" +
				"<table class='emp-nat-table'><thead><tr><th>الجنس</th><th class='num'>العدد</th><th class='num'>الأجور</th><th class='num'>متوسط الأجر</th><th>الحصة من الأجور</th></tr></thead>" +
				"<tbody>" + line("male", "ذكور") + line("female", "إناث") + "</tbody>" +
				"<tfoot><tr><td>الإجمالي</td><td class='num'>" + count(totalCnt) + "</td><td class='num'>" + money(totalWage) + "</td>" +
				"<td class='num'>" + fmt(totalCnt ? totalWage / totalCnt : 0) + "</td><td></td></tr></tfoot></table></div>";
		}
		$page.find("#emp-breakdown").html(
			natPanel("السعوديون", "nat-saudi", "saudi") + natPanel("غير السعوديين", "nat-nonsaudi", "nonsaudi")
		);

		// ---- Charts ----
		var charts = d.charts || {};
		var chartBox = function (title, id, cls) {
			return '<div class="emp-card emp-chart ' + (cls || "") + '"><h3>' + title + '</h3><div class="chart-wrap" id="' + id + '"></div>' +
				'<div class="emp-legend" id="' + id + '-legend"></div></div>';
		};
		$page.find("#emp-charts").html(
			chartBox("الأجور حسب الجنسية والجنس", "emp-chart-sal", "wide") +
			chartBox("سعودي / غير سعودي", "emp-chart-sn") +
			chartBox("ذكور / إناث", "emp-chart-mf")
		);

		function makeChart(id, ch, type, colors) {
			var el = document.getElementById(id);
			if (!el || !ch) return;
			var datasets = ch.datasets || (ch.values ? [{ values: ch.values }] : []);
			var hasData = datasets.some(function (ds) { return (ds.values || []).some(function (v) { return v; }); });
			if (!hasData) { el.innerHTML = '<div class="chart-empty">لا توجد بيانات</div>'; return; }
			var opts = {
				data: { labels: ch.labels, datasets: datasets },
				type: type,
				height: 240,
				colors: colors,
				axisOptions: { xAxisMode: "tick", yAxisMode: "span", shortenYAxisNumbers: 1 },
				tooltipOptions: { formatTooltipY: function (v) { return type === "bar" ? fmt(v) + " " + state.cur : count(v); } }
			};
			if (type === "bar") opts.barOptions = { spaceRatio: 0.45 };
			new frappe.Chart(el, opts);

			// HTML legend (the SVG legend clips Arabic labels in RTL pages).
			var items;
			if (ch.datasets) {
				items = datasets.map(function (ds, i) {
					var total = (ds.values || []).reduce(function (a, b) { return a + (b || 0); }, 0);
					return { label: ds.name, color: colors[i], value: fmt(total) + " " + state.cur };
				});
			} else {
				var sum = ch.values.reduce(function (a, b) { return a + (b || 0); }, 0);
				items = ch.labels.map(function (l, i) {
					return { label: l, color: colors[i], value: count(ch.values[i]) + " · " + (sum ? (ch.values[i] * 100 / sum).toFixed(1) : 0) + "%" };
				});
			}
			$("#" + id + "-legend").html(items.map(function (it) {
				return '<span class="lg-item"><span class="lg-dot" style="background:' + it.color + '"></span>' +
					gastat.esc(it.label) + ' <b dir="ltr">' + it.value + "</b></span>";
			}).join(""));
		}
		setTimeout(function () {
			makeChart("emp-chart-sal", charts.salary_by_gender, "bar", [COLORS.male, COLORS.female]);
			makeChart("emp-chart-sn", charts.saudi_vs_nonsaudi, "donut", [COLORS.saudi, COLORS.nonsaudi]);
			makeChart("emp-chart-mf", charts.male_vs_female, "donut", [COLORS.male, COLORS.female]);
		}, 50);

		refreshTable(d);

		$page.find("#emp-empty").hide();
		$page.find("#emp-results").show();
	}

	function showLoading(v) { $page.find("#emp-loading").css("display", v ? "flex" : "none"); }
	function showError(msg) {
		$page.find("#emp-results").hide();
		$page.find("#emp-empty").show();
		$page.find("#emp-error").text(msg || "حدث خطأ أثناء توليد التقرير.");
	}
	function extractError(r) {
		try { var e = JSON.parse(r._server_messages); return JSON.parse(e[0]).message || "خطأ غير معروف"; }
		catch (err) { return "خطأ غير معروف"; }
	}
}
