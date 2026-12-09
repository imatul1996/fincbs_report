// Copyright (c) 2026, atul and contributors
// For license information, please see license.txt

frappe.query_reports["Drishti Manpower budget"] = {
	filters: [
		{
			fieldname: "zone",
			label: __("Zone"),
			fieldtype: "Link",
			options: "Zone",
		},
		{
			fieldname: "sol_id",
			label: __("SOL ID"),
			fieldtype: "Data",
		},
		{
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Sahayog Branch",
		},
	],

	formatter: function (value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "update_budget") {
			return `<button class="btn btn-xs btn-primary update-budget-btn" data-branch="${frappe.utils.escape_html(data.name || "")}">Update</button>`;
		}
		return value;
	},

	onload: function (report) {
		if (!document.getElementById("drishti-manpower-budget-highlight-style")) {
			const style = document.createElement("style");
			style.id = "drishti-manpower-budget-highlight-style";
			style.textContent = `
				.dt-row:hover .dt-cell,
				.dt-row.dt-row--highlight .dt-cell {
					background-color: #b7e4d9 !important;
				}
				.dt-row:hover,
				.dt-row.dt-row--highlight {
					background-color: #b7e4d9 !important;
				}
			`;
			document.head.appendChild(style);
		}

		$(report.page.main).off("click", ".update-budget-btn").on("click", ".update-budget-btn", function () {
			const branch = $(this).data("branch");
			if (!branch) return;
			openBudgetDialog(branch, report);
		});

		// If cursor rests on a row for 7 seconds, show the same update popup.
		let rowHoverTimer = null;
		const clearRowHoverTimer = function () {
			if (rowHoverTimer) {
				clearTimeout(rowHoverTimer);
				rowHoverTimer = null;
			}
		};
		$(report.page.main)
			.off("mouseenter.drishtiManpowerHover mouseleave.drishtiManpowerHover", ".dt-row")
			.on("mouseenter.drishtiManpowerHover", ".dt-row", function () {
				clearRowHoverTimer();
				const $row = $(this);
				rowHoverTimer = setTimeout(function () {
					if ($(".modal.show").length) return;
					const branch = $row.find(".update-budget-btn").data("branch");
					if (!branch) return;
					openBudgetDialog(branch, report);
				}, 7000);
			})
			.on("mouseleave.drishtiManpowerHover", ".dt-row", function () {
				clearRowHoverTimer();
			});
	},
};

function getDesignationAbbr(name) {
	const raw = String(name || "").trim();
	if (!raw) return "";
	const upper = raw.toUpperCase();
	const known = {
		"BRANCH MANAGER": "BM",
		"BRANCH OPERATION MANAGER": "BOM",
		"ASSISTANT BRANCH MANAGER": "ABM",
		"BLOCK DEVELOPMENT OFFICER": "BDO",
		"BUSINESS DEVELOPMENT EXECUTIVE": "BDE",
		"RELATIONSHIP OFFICER": "RO",
		"ZONAL OFFICER": "ZO",
		"CLUSTER HEAD": "CH",
		"AREA MANAGER": "AM",
		"REGIONAL MANAGER": "RM",
		"CHIEF MANAGER": "CM",
		"BRANCH CREDIT MANAGER": "BCM",
		"CUSTOMER SERVICE OFFICER": "CSO",
	};
	if (known[upper]) return known[upper];
	const parts = raw.split(/[\s\/-]+/).filter(Boolean);
	if (parts.length === 1) return parts[0].slice(0, 3).toUpperCase();
	return parts.map((p) => p[0]).join("").toUpperCase().slice(0, 6);
}

function openBudgetDialog(branch, report) {
	frappe.call({
		method: "custom_report.custom_report.report.drishti_manpower_budget.drishti_manpower_budget.get_branch_budgeted_staff",
		args: { branch },
		callback: function (r) {
			const data = r.message || {};
			const rows = data.budgeted_staff || [];
			const esc = (v) => frappe.utils.escape_html(String(v ?? ""));

			let html = `
				<div style="margin-bottom: 10px; font-size: 13px;">
					<strong>Branch:</strong> ${esc(data.branch || "")} (${esc(data.name || "")})
				</div>
				<div style="overflow:auto;">
					<table class="table table-bordered table-sm" style="margin-bottom:0;">
						<thead>
							<tr>
								${rows.map((row) => `<th style="white-space:nowrap;" title="${esc(row.designation || "")}">${esc(getDesignationAbbr(row.designation) || row.designation || "")}</th>`).join("")}
							</tr>
						</thead>
						<tbody>
							<tr>
								${rows.map((row, idx) => `
									<td style="min-width:120px;">
										<input type="number" min="0" step="1" class="form-control input-sm budget-input"
											data-designation="${esc(row.designation || "")}"
											value="${esc(row.staff_budget ?? 0)}" />
									</td>
								`).join("")}
							</tr>
						</tbody>
					</table>
				</div>
			`;

			if (!rows.length) {
				html = `
					<div style="margin-bottom: 10px; font-size: 13px;">
						<strong>Branch:</strong> ${esc(data.branch || "")} (${esc(data.name || "")})
					</div>
					<div class="text-muted">No Budgeted Staff rows found.</div>
				`;
			}

			const d = new frappe.ui.Dialog({
				title: __("Update Budget - {0}", [data.branch || branch]),
				size: "extra-large",
				fields: [
					{
						fieldtype: "HTML",
						fieldname: "budget_html",
					},
				],
				primary_action_label: __("Save"),
				primary_action: function () {
					const updates = [];
					d.$wrapper.find(".budget-input").each(function () {
						updates.push({
							designation: $(this).data("designation"),
							staff_budget: $(this).val(),
						});
					});

					frappe.call({
						method: "custom_report.custom_report.report.drishti_manpower_budget.drishti_manpower_budget.update_branch_budgeted_staff",
						args: {
							branch: data.name || branch,
							budgeted_staff: updates,
						},
						freeze: true,
						freeze_message: __("Updating Budget..."),
						callback: function () {
							frappe.show_alert({ message: __("Budget updated"), indicator: "green" });
							d.hide();
							report.refresh();
						},
					});
				},
			});

			d.show();
			d.fields_dict.budget_html.$wrapper.html(html);
		},
	});
}
