function format_app_display_name(app_name) {
	var tokens = {
		erpnext: "ERPNext",
		erp: "ERP",
		sl: "SL",
		hrms: "HRMS",
		hr: "HR",
		crm: "CRM",
		pos: "POS",
		api: "API",
		ui: "UI",
		ai: "AI",
	};
	var cleaned = (app_name || "")
		.replace(/[^a-zA-Z0-9]+/g, " ")
		.trim()
		.replace(/\s+/g, " ");
	if (!cleaned || !/^[a-zA-Z]/.test(cleaned)) {
		return "";
	}
	return cleaned
		.split(" ")
		.map((word) => {
			var lower = word.toLowerCase();
			if (Object.prototype.hasOwnProperty.call(tokens, lower)) {
				return tokens[lower];
			}
			if (word === lower) {
				return word.charAt(0).toUpperCase() + word.slice(1);
			}
			return word;
		})
		.join(" ");
}

function derive_app_name_from_url(repo_link) {
	var raw = (repo_link || "").trim().replace(/\/+$/, "");
	if (!raw || !raw.includes("/")) {
		return "";
	}
	var repo = raw.split("/").pop() || "";
	if (repo.endsWith(".git")) {
		repo = repo.slice(0, -4);
	}
	return format_app_display_name(repo);
}

function open_add_new_app_dialog(listview) {
	const d = new frappe.ui.Dialog({
		title: __("Add New App"),
		fields: [
			{
				fieldname: "repo_link",
				fieldtype: "Data",
				label: __("GitHub Repository Link"),
				reqd: 1,
				placeholder: "https://github.com/owner/repo.git",
				onchange() {
					const current_name = (d.get_value("app_name") || "").trim();
					if (!current_name) {
						const suggested = derive_app_name_from_url(d.get_value("repo_link"));
						if (suggested) {
							d.set_value("app_name", suggested);
						}
					}
				},
			},
			{
				fieldname: "app_name",
				fieldtype: "Data",
				label: __("App Name"),
				description: __(
					"Auto-filled from GitHub URL if left blank (e.g. ERPNext Sri Lanka — letters, digits, and spaces only)"
				),
			},
			{
				fieldname: "branch",
				fieldtype: "Data",
				label: __("Branch"),
				default: "main",
				reqd: 1,
			},
			{
				fieldname: "grant_roles",
				fieldtype: "Small Text",
				label: __("Grant Access to Roles"),
				default: "System Manager",
				description: __("Comma-separated roles to grant Desk & module access after install"),
			},
			{
				fieldname: "install_now",
				fieldtype: "Check",
				label: __("Install Immediately"),
				default: 1,
			},
		],
		primary_action_label: __("Add & Install"),
		primary_action(values) {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.add_new_app",
				args: values,
				freeze: true,
				freeze_message: __("Adding app..."),
				callback(r) {
					d.hide();
					const res = r.message || {};
					frappe.show_alert({
						message: __("App {0} ({1}).", [res.name || values.app_name, res.status || "Added"]),
						indicator: res.status === "Installing" ? "orange" : "green",
					});
					if (listview) {
						listview.refresh();
					}
				},
			});
		},
	});
	d.show();
}

// Display formatter uses top-level format_app_display_name helper.

frappe.listview_settings["App Installer"] = {
	hide_name_column: true,
	add_fields: ["status", "app_name", "installed_version", "available_version", "update_status", "commits_behind"],

	formatters: {
		app_name(value) {
			return frappe.utils.escape_html(format_app_display_name(value));
		},

		available_version(value, df, doc) {
			var esc = frappe.utils.escape_html;
			var ver = (value || "").trim();
			var installed_ver = (doc && doc.installed_version ? String(doc.installed_version) : "").trim();
			var behind = (doc && parseInt(doc.commits_behind, 10)) || 0;
			var update_status = (doc && doc.update_status) || "Unknown";
			var color_map = {
				"Update Available": "blue",
				"Up to Date": "green",
				Updating: "orange",
				Unknown: "gray",
			};
			var color = color_map[update_status] || "gray";
			var badge = `<span class="indicator-pill ${color}" style="margin-left: 6px;">${esc(__(update_status))}</span>`;
			var suffix =
				update_status === "Update Available" && behind > 0 && (!ver || ver === installed_ver)
					? ` <span class="text-muted">(+${behind})</span>`
					: "";
			var ver_html = ver
				? `<span>${esc(ver)}${suffix}</span>`
				: behind > 0
					? `<span class="text-muted">+${behind}</span>`
					: `<span class="text-muted">&mdash;</span>`;
			return ver_html + badge;
		},
	},

	refresh(listview) {
		if (!listview || !listview.$result) {
			return;
		}
		if (listview._busy_poll_timer) {
			clearTimeout(listview._busy_poll_timer);
			listview._busy_poll_timer = null;
		}
		listview.$result.find(".list-subject a").each(function () {
			var $link = $(this);
			var raw_name = $link.attr("data-name") || $link.text();
			var formatted = format_app_display_name(raw_name);
			if (formatted) {
				$link.text(formatted);
				$link.attr("title", formatted);
			}
		});
		var has_busy = (listview.data || []).some(
			(d) =>
				d &&
				(d.status === "Installing" || d.status === "Uninstalling" || d.update_status === "Updating")
		);
		if (has_busy) {
			listview._busy_poll_timer = setTimeout(() => {
				if (typeof cur_list !== "undefined" && cur_list === listview && listview.refresh) {
					listview.refresh();
				}
			}, 5000);
		}
	},

	onload(listview) {
		listview.page.add_inner_button(__("Add New App"), () => open_add_new_app_dialog(listview));
		listview.page.add_inner_button(__("Check Updates"), () => {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.check_updates",
				freeze: true,
				freeze_message: __("Checking updates for installed apps..."),
				callback(r) {
					var res = r.message || {};
					var updates = (res.updates_available || []).length;
					var checked = (res.checked || []).length;
					var errors = res.errors || [];
					frappe.show_alert({
						message: __("Checked {0} app(s): {1} update(s) available.", [checked, updates]),
						indicator: errors.length ? "orange" : updates ? "blue" : "green",
					});
					if (errors.length) {
						var err_lines = errors
							.map(
								(e) =>
									"<li><strong>" +
									frappe.utils.escape_html(e.name || "") +
									":</strong> " +
									frappe.utils.escape_html(e.error || "") +
									"</li>"
							)
							.join("");
						frappe.msgprint({
							title: __("Some Update Checks Failed"),
							indicator: "orange",
							message: "<ul>" + err_lines + "</ul>",
						});
					}
					listview.refresh();
				},
			});
		});
		listview.page.add_inner_button(__("Sync Installed Apps"), () => {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.sync_installed_apps",
				freeze: true,
				freeze_message: __("Syncing installed apps..."),
				callback(r) {
					var res = r.message || {};
					frappe.show_alert({
						message: __("Synced apps: {0} created, {1} updated.", [
							(res.created || []).length,
							(res.updated || []).length,
						]),
						indicator: "green",
					});
					listview.refresh();
				},
			});
		});
	},

	get_indicator(doc) {
		if (doc.status === "Installing") {
			return [__("Installing"), "orange", "status,=,Installing"];
		}
		if (doc.status === "Uninstalling") {
			return [__("Uninstalling"), "orange", "status,=,Uninstalling"];
		}
		if (doc.status === "Installed" && doc.update_status === "Updating") {
			return [__("Updating"), "orange", "update_status,=,Updating"];
		}
		if (doc.status === "Installed" && doc.update_status === "Update Available") {
			return [__("Update Available"), "blue", "update_status,=,Update Available"];
		}
		var color_map = {
			"Not Installed": "gray",
			Installed: "green",
			Failed: "red",
		};
		var status = doc.status || "Not Installed";
		return [__(status), color_map[status] || "gray", `status,=,${status}`];
	},
};
