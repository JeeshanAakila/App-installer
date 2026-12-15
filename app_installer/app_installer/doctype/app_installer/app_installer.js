function to_module_slug(app_name) {
	return (app_name || "")
		.trim()
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, "_")
		.replace(/^_+|_+$/g, "");
}

function is_protected_core_app(app_name) {
	return ["frappe", "erpnext", "hrms", "payments", "webshop", "app_installer"].includes(
		to_module_slug(app_name)
	);
}

function is_app_busy(doc) {
	if (!doc) {
		return false;
	}
	return (
		doc.status === "Installing" ||
		doc.status === "Uninstalling" ||
		doc.update_status === "Updating"
	);
}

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

function derive_app_name_from_repo(repo_link) {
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

function stop_install_polling(frm) {
	if (frm._install_poll_timer) {
		clearInterval(frm._install_poll_timer);
		frm._install_poll_timer = null;
	}
}

function start_install_polling(frm) {
	stop_install_polling(frm);
	if (frm.is_new() || !is_app_busy(frm.doc)) {
		return;
	}

	frm._install_poll_timer = setInterval(() => {
		if (cur_frm !== frm || !is_app_busy(frm.doc)) {
			stop_install_polling(frm);
			return;
		}
		if (frm.doc.status === "Uninstalling") {
			frappe.call({
				method: "frappe.client.get_value",
				args: {
					doctype: "App Installer",
					filters: { name: frm.doc.name },
					fieldname: ["status", "log"],
				},
				callback(r) {
					if (cur_frm !== frm) {
						stop_install_polling(frm);
						return;
					}
					var msg = r && r.message;
					if (!msg || !msg.status) {
						stop_install_polling(frm);
						frappe.show_alert({
							message: __("{0} uninstalled and removed.", [frm.doc.app_name || frm.doc.name]),
							indicator: "green",
						});
						frappe.set_route("List", "App Installer");
						return;
					}
					if (msg.status === "Failed") {
						stop_install_polling(frm);
						frm.reload_doc();
						return;
					}
					if (msg.log && frm.doc.log !== msg.log) {
						frm.doc.log = msg.log;
						frm.refresh_field("log");
					}
				},
				error() {
					stop_install_polling(frm);
				},
			});
			return;
		}
		frappe.call({
			method: "frappe.client.get_value",
			args: {
				doctype: "App Installer",
				filters: { name: frm.doc.name },
				fieldname: ["status", "update_status", "log"],
			},
			callback(r) {
				if (cur_frm !== frm) {
					stop_install_polling(frm);
					return;
				}
				var msg = r && r.message;
				if (!msg) {
					return;
				}
				if (msg.log && frm.doc.log !== msg.log) {
					frm.doc.log = msg.log;
					frm.refresh_field("log");
				}
				if (msg.status !== "Installing" && msg.update_status !== "Updating") {
					stop_install_polling(frm);
					frm.reload_doc();
				}
			},
			error() {
				// Ignore transient errors while web server reloads during install/update.
				if (cur_frm !== frm) {
					stop_install_polling(frm);
				}
			},
		});
	}, 4000);
}

function save_if_needed_then(frm, fn) {
	if (frm.is_new() || frm.is_dirty()) {
		frm.save().then(() => fn());
	} else {
		fn();
	}
}

function run_enqueue_install(frm, force_retry) {
	save_if_needed_then(frm, () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_install",
			args: { name: frm.doc.name, force_retry: force_retry ? 1 : 0 },
			freeze: true,
			freeze_message: __("Queueing app installation..."),
			callback() {
				frappe.show_alert({
					message: __("Installation queued for {0}.", [frm.doc.app_name || frm.doc.name]),
					indicator: "orange",
				});
				frm.reload_doc();
			},
		});
	});
}

function run_check_updates(frm) {
	save_if_needed_then(frm, () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.check_updates",
			args: { name: frm.doc.name },
			freeze: true,
			freeze_message: __("Checking for updates..."),
			callback(r) {
				var res = r.message || {};
				var has_update = res.update_status === "Update Available";
				frappe.show_alert({
					message: has_update
						? __("Update available for {0} ({1} commit(s) behind).", [
								frm.doc.app_name || frm.doc.name,
								res.commits_behind || 0,
						  ])
						: __("{0} is up to date.", [frm.doc.app_name || frm.doc.name]),
					indicator: has_update ? "blue" : "green",
				});
				frm.reload_doc();
			},
		});
	});
}

function run_enqueue_update(frm) {
	if (is_app_busy(frm.doc)) {
		frappe.msgprint(__("An operation is already in progress for this app."));
		return;
	}
	if (frm.doc.status !== "Installed") {
		frappe.msgprint(__("App must be Installed before updating."));
		return;
	}
	save_if_needed_then(frm, () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_update",
			args: { name: frm.doc.name },
			freeze: true,
			freeze_message: __("Queueing app update..."),
			callback() {
				frappe.show_alert({
					message: __("Update queued for {0}.", [frm.doc.app_name || frm.doc.name]),
					indicator: "orange",
				});
				frm.reload_doc();
			},
		});
	});
}

function open_uninstall_dialog(frm) {
	if (is_protected_core_app(frm.doc.app_name)) {
		frappe.msgprint(__("Protected core app '{0}' cannot be uninstalled.", [frm.doc.app_name]));
		return;
	}
	if (is_app_busy(frm.doc)) {
		frappe.msgprint(__("An operation is already in progress for this app."));
		return;
	}
	if (frm.doc.status !== "Installed" && frm.doc.status !== "Failed") {
		frappe.msgprint(__("App is not currently Installed."));
		return;
	}

	var d = new frappe.ui.Dialog({
		title: __("Uninstall {0}", [frm.doc.app_name || frm.doc.name]),
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "warning_html",
				options:
					"<p class='text-danger'>" +
					__(
						"This will back up the site, uninstall <strong>{0}</strong> from the active site, remove it from bench (if checked), and delete this App Installer entry.",
						[frappe.utils.escape_html(frm.doc.app_name || frm.doc.name)]
					) +
					"</p>",
			},
			{
				fieldname: "remove_from_bench",
				fieldtype: "Check",
				label: __("Also remove app from bench (bench remove-app)"),
				default: 1,
			},
		],
		primary_action_label: __("Uninstall"),
		primary_action(values) {
			d.hide();
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_uninstall",
				args: {
					name: frm.doc.name,
					remove_from_bench: values && values.remove_from_bench ? 1 : 0,
				},
				freeze: true,
				freeze_message: __("Queueing app uninstall..."),
				callback() {
					stop_install_polling(frm);
					frappe.show_alert({
						message: __("Uninstall queued for {0}.", [frm.doc.app_name || frm.doc.name]),
						indicator: "orange",
					});
					frappe.set_route("List", "App Installer");
				},
			});
		},
	});
	d.get_primary_btn().removeClass("btn-primary").addClass("btn-danger");
	d.show();
}

function run_grant_access(frm) {
	save_if_needed_then(frm, () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.grant_app_access",
			args: { name: frm.doc.name, roles: frm.doc.grant_roles || "System Manager" },
			freeze: true,
			freeze_message: __("Configuring app access..."),
			callback(r) {
				var res = r.message || {};
				frappe.show_alert({
					message: __("Access updated for {0} ({1}).", [
						frm.doc.app_name || frm.doc.name,
						(res.roles || []).join(", ") || __("Default"),
					]),
					indicator: "green",
				});
				frm.reload_doc();
			},
		});
	});
}

function render_update_headline(frm) {
	frm.dashboard.clear_headline();
	if (frm.is_new() || frm.doc.status !== "Installed" || frm.doc.update_status !== "Update Available") {
		return;
	}
	var esc = frappe.utils.escape_html;
	var version_part = "";
	if (frm.doc.installed_version || frm.doc.available_version) {
		version_part =
			" (" +
			esc(frm.doc.installed_version || "?") +
			" &rarr; " +
			esc(frm.doc.available_version || "?") +
			")";
	}
	var behind_part = frm.doc.commits_behind
		? " &middot; " + esc(String(frm.doc.commits_behind)) + " commit(s) behind"
		: "";
	var summary_part = frm.doc.latest_commit_summary
		? " &middot; <code>" + esc(frm.doc.latest_commit_summary) + "</code>"
		: "";
	frm.dashboard.set_headline_alert(
		__("Update Available") + version_part + behind_part + summary_part,
		"blue"
	);
}

frappe.ui.form.on("App Installer", {
	setup(frm) {
		$(frm.wrapper).on("remove", () => stop_install_polling(frm));
	},

	repo_link(frm) {
		if (frm.is_new() && !frm.doc.app_name && frm.doc.repo_link) {
			var suggested = derive_app_name_from_repo(frm.doc.repo_link);
			if (suggested) {
				frm.set_value("app_name", suggested);
			}
		}
	},

	refresh(frm) {
		stop_install_polling(frm);
		render_update_headline(frm);

		var is_core = is_protected_core_app(frm.doc.app_name);
		var can_uninstall =
			(frm.doc.status === "Installed" || frm.doc.status === "Failed") && !is_core;
		frm.toggle_display("uninstall_btn", can_uninstall);

		if (frm.is_new()) {
			return;
		}

		if (is_app_busy(frm.doc)) {
			frm.page.clear_primary_action();
			if (frm.doc.status === "Installing") {
				frm.add_custom_button(__("Retry Install"), () => run_enqueue_install(frm, 1));
			}
			start_install_polling(frm);
			return;
		}

		if (frm.doc.status === "Installed" && frm.doc.update_status === "Update Available") {
			frm.page.set_primary_action(__("Update"), () => run_enqueue_update(frm));
		} else {
			frm.page.set_primary_action(__("Install"), () => run_enqueue_install(frm, 0));
		}

		if (frm.doc.status === "Installed") {
			frm.add_custom_button(__("Check Update"), () => run_check_updates(frm));
			frm.add_custom_button(__("Update"), () => run_enqueue_update(frm));
			frm.add_custom_button(__("Add Access"), () => run_grant_access(frm));
		}
		if (can_uninstall) {
			var $uninstall_btn = frm.add_custom_button(__("Uninstall"), () =>
				open_uninstall_dialog(frm)
			);
			$uninstall_btn.removeClass("btn-default btn-secondary").addClass("btn-danger");
		}
	},

	install_btn(frm) {
		if (frm.doc.status === "Installing") {
			frappe.confirm(
				__("Installation is marked as Installing. Retry installation now?"),
				() => run_enqueue_install(frm, 1)
			);
			return;
		}
		if (is_app_busy(frm.doc)) {
			frappe.msgprint(__("An operation is already in progress for this app."));
			return;
		}
		run_enqueue_install(frm, 0);
	},

	update_btn(frm) {
		run_enqueue_update(frm);
	},

	uninstall_btn(frm) {
		open_uninstall_dialog(frm);
	},

	grant_access_btn(frm) {
		run_grant_access(frm);
	},
});
