import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

try:
	import frappe as _real_frappe  # noqa: F401
	HAS_REAL_FRAPPE = True
except ImportError:
	HAS_REAL_FRAPPE = False


def _install_local_stubs():
	"""Install lightweight Frappe stubs when running tests outside a bench."""
	docs_db = {}
	notifications_db = []

	class ValidationError(Exception):
		pass

	class PermissionError(Exception):
		pass

	frappe = types.ModuleType("frappe")
	frappe.__version__ = "16.55.2"
	frappe._ = lambda s: s
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError
	frappe.local = types.SimpleNamespace(
		site="erp.localhost",
		notifications=notifications_db,
		system_manager_users=["Administrator", "manager@example.com"],
		modules={},
	)
	frappe.session = types.SimpleNamespace(user="Administrator")
	frappe.throw = lambda msg, exc=ValidationError: (_ for _ in ()).throw(exc(msg))
	frappe.whitelist = lambda *a, **kw: (lambda fn: fn)
	frappe.get_roles = lambda user=None: getattr(frappe.local, "user_roles", ["System Manager"])
	frappe.get_installed_apps = lambda: getattr(frappe.local, "installed_apps", ["frappe", "erpnext"])
	frappe.get_module = lambda name: frappe.local.modules[name]
	frappe.enqueue = MagicMock()

	def _db_exists(dt, name=None):
		if dt == "App Installer":
			return name in docs_db
		if dt == "DocType" and name in ("App Installer", "Notification Log"):
			return True
		if dt == "Role":
			return True
		return False

	def _get_all(doctype, filters=None, pluck=None, **kwargs):
		filters = filters or {}
		if doctype == "App Installer":
			rows = []
			for doc in docs_db.values():
				if all(getattr(doc, k, None) == v for k, v in filters.items()):
					rows.append(doc.name if pluck == "name" else doc)
			return rows
		if doctype == "Has Role":
			return list(getattr(frappe.local, "system_manager_users", []))
		if doctype == "User":
			return list(getattr(frappe.local, "system_manager_users", []))
		return []

	frappe.get_all = _get_all
	frappe.db = types.SimpleNamespace(
		commit=MagicMock(),
		exists=_db_exists,
	)

	def only_for(roles):
		allowed = {roles} if isinstance(roles, str) else set(roles)
		current = set(frappe.get_roles())
		if not allowed.intersection(current):
			raise PermissionError("Not permitted")

	frappe.only_for = only_for

	class Document:
		def __init__(self, *args, **kwargs):
			for k, v in kwargs.items():
				setattr(self, k, v)

		def check_permission(self, ptype="read"):
			return True

		def save(self):
			if not getattr(self, "name", None) and getattr(self, "app_name", None):
				self.name = self.app_name
			docs_db[self.name] = self
			return self

		def insert(self):
			return self.save()

		def db_set(self, field, value):
			setattr(self, field, value)
			docs_db[self.name] = self

	def _get_doc(dt, name=None):
		if isinstance(dt, dict):
			doctype = dt.get("doctype")
			if doctype == "Notification Log":
				class NotificationDoc(Document):
					def insert(self, ignore_permissions=False):
						notifications_db.append(self)
						return self

				return NotificationDoc(**dt)
			return AppInstaller(**dt)
		return docs_db[name]

	frappe.get_doc = _get_doc

	def _delete_doc(dt, name, ignore_permissions=False, force=False):
		if dt == "App Installer":
			docs_db.pop(name, None)

	frappe.delete_doc = _delete_doc

	def _rename_doc(dt, old, new, force=False, merge=False):
		if dt == "App Installer" and old in docs_db:
			doc_obj = docs_db.pop(old)
			doc_obj.name = new
			if hasattr(doc_obj, "app_name"):
				doc_obj.app_name = new
			docs_db[new] = doc_obj
		return new

	frappe.rename_doc = _rename_doc

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.get_bench_path = lambda: "/tmp/frappe-bench"
	utils_mod.now_datetime = lambda: "2026-12-09 10:15:00"
	frappe.utils = utils_mod

	model_mod = types.ModuleType("frappe.model")
	doc_mod = types.ModuleType("frappe.model.document")
	doc_mod.Document = Document

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils_mod,
			"frappe.model": model_mod,
			"frappe.model.document": doc_mod,
		}
	)
	return docs_db


if not HAS_REAL_FRAPPE:
	_DOCS_DB = _install_local_stubs()
else:
	_DOCS_DB = None

import frappe
from app_installer.app_installer.doctype.app_installer.app_installer import (
	PROTECTED_CORE_APPS,
	AppInstaller,
	_ensure_app_in_apps_txt,
	_extract_version_from_source,
	_get_dependency_branch,
	_read_installed_version,
	_read_required_apps,
	_reload_web_server,
	_run_install_job,
	_run_uninstall_job,
	_run_update_job,
	_touch_dev_web_reloader,
	add_new_app,
	check_updates,
	derive_app_name_from_repo,
	enqueue_install,
	enqueue_uninstall,
	enqueue_update,
	grant_app_access,
	is_protected_core_app,
	normalize_app_name,
	parse_grant_roles,
	scheduled_check_updates,
	sync_installed_apps,
	validate_app_installer_inputs,
)
from app_installer.permissions import has_app_permission


class TestAppInstaller(unittest.TestCase):
	def setUp(self):
		if not HAS_REAL_FRAPPE:
			_DOCS_DB.clear()
			frappe.local.notifications.clear()
			frappe.local.modules.clear()
			frappe.local.user_roles = ["System Manager"]
			frappe.local.installed_apps = ["frappe", "erpnext"]
			frappe.enqueue.reset_mock()
			frappe.db.commit.reset_mock()

	def test_valid_github_urls_pass(self):
		valid_urls = [
			"https://github.com/JeeshanAakila/ERPNext_Master",
			"https://github.com/JeeshanAakila/ERPNext_Master.git",
			"https://github.com/frappe/erpnext/",
			"https://github.com/my-org_1/my.custom-app.git",
		]
		for url in valid_urls:
			validate_app_installer_inputs("SL Bank Reconciliation", url, "main")

	def test_rejects_invalid_and_shell_injection_urls(self):
		invalid_urls = [
			"",
			"http://github.com/org/repo",
			"file:///tmp/repo",
			"git@github.com:org/repo.git",
			"https://gitlab.com/org/repo.git",
			"https://github.com/org/repo.git;rm -rf /",
			"https://github.com/org/repo$(whoami)",
			"https://github.com/org/repo`id`",
			"https://github.com/org/repo | cat /etc/passwd",
			"https://github.com/org/../repo",
			"https://github.com/org/repo\n",
		]
		for url in invalid_urls:
			with self.subTest(url=url):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs("My App", url, "main")

	def test_rejects_invalid_app_names(self):
		invalid_names = [
			"",
			"sl_bank_reconciliation",
			"erpnext_sri_lanka",
			"my_app",
			"My_app",
			"my-app",
			"1app",
			"app@1",
			"app;ls",
			"app\n",
		]
		for app_name in invalid_names:
			with self.subTest(app_name=app_name):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs(app_name, "https://github.com/org/repo.git", "main")

		for valid_name in [
			"ERPNext Sri Lanka",
			"SL Bank Reconciliation",
			"Payroll ERP Next",
			"Payroll 2026 App",
		]:
			with self.subTest(valid_name=valid_name):
				validate_app_installer_inputs(valid_name, "https://github.com/org/repo.git", "main")

		validate_app_installer_inputs(
			"sl_bank_reconciliation",
			"https://github.com/org/repo.git",
			"main",
			allow_legacy_app_name=True,
		)

	def test_rejects_invalid_branches(self):
		invalid_branches = [
			"",
			"../main",
			"feature/../secret",
			"main;whoami",
			"main $(id)",
			"main\n",
		]
		for branch in invalid_branches:
			with self.subTest(branch=branch):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs("My App", "https://github.com/org/repo.git", branch)

		# Valid branches with slashes/dots/hyphens pass
		validate_app_installer_inputs("My App", "https://github.com/org/repo.git", "release/v1.0-rc1")

	def test_system_manager_permission_enforcement(self):
		if HAS_REAL_FRAPPE:
			prev_user = frappe.session.user
			try:
				frappe.set_user("Guest")
				self.assertFalse(has_app_permission())
				with self.assertRaises(frappe.PermissionError):
					enqueue_install("nonexistent_app")
			finally:
				frappe.set_user(prev_user)
			return

		doc = AppInstaller(
			name="SL Bank Reconciliation",
			app_name="SL Bank Reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Not Installed",
		)
		doc.save()

		frappe.local.user_roles = ["Accounts User"]
		self.assertFalse(has_app_permission())
		with self.assertRaises(frappe.PermissionError):
			enqueue_install("SL Bank Reconciliation")

		frappe.local.user_roles = ["System Manager"]
		self.assertTrue(has_app_permission())
		res = enqueue_install("SL Bank Reconciliation")
		self.assertEqual(res["status"], "Installing")
		frappe.enqueue.assert_called_once()

		# Duplicate enqueue while Installing is rejected
		with self.assertRaises(frappe.ValidationError):
			enqueue_install("SL Bank Reconciliation")

	def test_run_install_job_executes_bench_without_shell(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="SL Bank Reconciliation",
			app_name="SL Bank Reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()

		fake_result = subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="OK\n", stderr="")
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_result) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=False),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=True),
		):
			_run_install_job("SL Bank Reconciliation")

		self.assertEqual(doc.status, "Installed")
		self.assertEqual(mock_run.call_count, 7)
		cmds = [call.args[0] for call in mock_run.call_args_list]
		self.assertIn("sl_bank_reconciliation", cmds[2])
		self.assertEqual(cmds[4][-2:], ["--app", "sl_bank_reconciliation"])
		self.assertEqual(cmds[6][-1], "restart")
		for call in mock_run.call_args_list:
			self.assertFalse(call.kwargs.get("shell", False))
			self.assertFalse(call.kwargs.get("check", True))
			self.assertIsInstance(call.args[0], list)

	def test_run_install_job_skips_existing_and_marks_failed_on_error(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="SL Bank Reconciliation",
			app_name="SL Bank Reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()
		frappe.local.installed_apps = ["frappe", "erpnext", "sl_bank_reconciliation"]

		results = [
			subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="backup ok\n", stderr=""),
			subprocess.CompletedProcess(args=["bench"], returncode=1, stdout="", stderr="migrate failed\n"),
		]
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=results) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=True),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=False),
		):
			_run_install_job("SL Bank Reconciliation")

		self.assertEqual(doc.status, "Failed")
		self.assertEqual(mock_run.call_count, 2)
		self.assertIn("Skipped (already present).", doc.log)
		self.assertIn("migrate failed", doc.log)

		# If install adds a module to apps.txt and then fails, apps.txt is rolled back cleanly
		with tempfile.TemporaryDirectory() as tmpdir:
			sites_dir = os.path.join(tmpdir, "sites")
			os.makedirs(sites_dir, exist_ok=True)
			os.makedirs(os.path.join(tmpdir, "apps", "broken_app"), exist_ok=True)
			apps_txt = os.path.join(sites_dir, "apps.txt")
			with open(apps_txt, "w", encoding="utf-8") as fh:
				fh.write("frappe\nerpnext\n")

			bdoc = AppInstaller(
				name="Broken App",
				app_name="Broken App",
				repo_link="https://github.com/org/broken_app.git",
				branch="main",
				status="Installing",
			)
			bdoc.save()
			frappe.local.installed_apps = ["frappe", "erpnext"]
			fail_steps = [
				subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="ok", stderr=""),
				subprocess.CompletedProcess(args=["bench"], returncode=1, stdout="", stderr="install broken"),
			]
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fail_steps),
			):
				_run_install_job("Broken App")

			self.assertEqual(bdoc.status, "Failed")
			with open(apps_txt, encoding="utf-8") as fh:
				self.assertEqual(fh.read(), "frappe\nerpnext\n")

	def test_ensure_app_in_apps_txt_handles_missing_newline_and_duplicates(self):
		with tempfile.TemporaryDirectory() as tmpdir:
			sites_dir = os.path.join(tmpdir, "sites")
			os.makedirs(sites_dir, exist_ok=True)
			apps_txt = os.path.join(sites_dir, "apps.txt")
			with open(apps_txt, "w", encoding="utf-8") as fh:
				fh.write("frappe\nerpnext")  # no trailing newline

			self.assertTrue(_ensure_app_in_apps_txt(tmpdir, "erpnext_sri_lanka"))
			self.assertFalse(_ensure_app_in_apps_txt(tmpdir, "erpnext_sri_lanka"))
			with open(apps_txt, encoding="utf-8") as fh:
				self.assertEqual(fh.read(), "frappe\nerpnext\nerpnext_sri_lanka\n")

	def test_read_required_apps_and_fetches_missing_dependency(self):
		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			hooks_dir = os.path.join(tmpdir, "apps", "worksight_hrms", "worksight_hrms")
			os.makedirs(hooks_dir, exist_ok=True)
			os.makedirs(os.path.join(tmpdir, "apps", "erpnext"), exist_ok=True)
			with open(os.path.join(hooks_dir, "hooks.py"), "w", encoding="utf-8") as fh:
				fh.write('app_name = "worksight_hrms"\nrequired_apps = ["frappe/erpnext", "hrms"]\n')

			self.assertEqual(_read_required_apps(tmpdir, "worksight_hrms"), ["erpnext", "hrms"])

			doc = AppInstaller(
				name="Worksight HRMS",
				app_name="Worksight HRMS",
				repo_link="https://github.com/AfhamSathath/worksight_hrms",
				branch="main",
				status="Installing",
			)
			doc.save()

			fake_result = subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="OK\n", stderr="")
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_result) as mock_run,
			):
				_run_install_job("Worksight HRMS")

			self.assertEqual(doc.status, "Installed")
			cmds = [call.args[0] for call in mock_run.call_args_list]
			self.assertTrue(any("get-app" in cmd and "hrms" in cmd and "version-16" in cmd for cmd in cmds))
			self.assertTrue(any("install-app" in cmd and "hrms" in cmd and "--force" in cmd for cmd in cmds))
			self.assertTrue(any("install-app" in cmd and "worksight_hrms" in cmd and "--force" in cmd for cmd in cmds))
			hrms_idx = next(i for i, cmd in enumerate(cmds) if "install-app" in cmd and "hrms" in cmd)
			ws_idx = next(i for i, cmd in enumerate(cmds) if "install-app" in cmd and "worksight_hrms" in cmd)
			self.assertLess(hrms_idx, ws_idx)
			self.assertTrue(all("--resolve-deps" not in cmd for cmd in cmds))
			self.assertTrue(any("build" in cmd and "hrms" in cmd for cmd in cmds))

	def test_get_dependency_branch_matches_erpnext_version_for_hrms(self):
		if HAS_REAL_FRAPPE:
			return

		fake_erpnext = types.ModuleType("erpnext")
		fake_erpnext.__version__ = "16.54.0"
		fake_ls_remote = subprocess.CompletedProcess(
			args=["git"],
			returncode=0,
			stdout=(
				"26789f7\trefs/tags/v16.54.0\n"
				"a010323\trefs/tags/v16.54.1\n"
				"a010323\trefs/tags/v16.54.1^{}\n"
			),
			stderr="",
		)
		with (
			patch.dict(sys.modules, {"erpnext": fake_erpnext}),
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_ls_remote),
		):
			self.assertEqual(_get_dependency_branch("hrms", "/tmp/frappe-bench"), "v16.54.1")

	def test_hooks_route_matches_frappe_major_version(self):
		if HAS_REAL_FRAPPE:
			return

		import importlib
		import app_installer.hooks as hooks_mod

		for version, expected_route in [
			("13.52.1", "/app/app-installer"),
			("14.80.0", "/app/app-installer"),
			("15.45.2", "/app/app-installer"),
			("16.63.1", "/desk/app-installer"),
		]:
			with patch.object(frappe, "__version__", version):
				importlib.reload(hooks_mod)
				self.assertEqual(hooks_mod.add_to_apps_screen[0]["route"], expected_route)

	def test_legacy_cli_flag_fallback_retries_without_unsupported_flags(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="SL Bank Reconciliation",
			app_name="SL Bank Reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()

		def fake_run(cmd, **kwargs):
			if "--skip-assets" in cmd:
				return subprocess.CompletedProcess(
					args=cmd, returncode=2, stdout="", stderr="Error: No such option: --skip-assets\n"
				)
			if "--force" in cmd:
				return subprocess.CompletedProcess(
					args=cmd, returncode=2, stdout="", stderr="Error: No such option: --force\n"
				)
			return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="OK\n", stderr="")

		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_run) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=False),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=True),
		):
			_run_install_job("SL Bank Reconciliation")

		self.assertEqual(doc.status, "Installed")
		cmds = [call.args[0] for call in mock_run.call_args_list]
		self.assertTrue(any("get-app" in cmd and "--skip-assets" not in cmd for cmd in cmds))
		self.assertTrue(any("install-app" in cmd and "--force" not in cmd for cmd in cmds))

	def test_derive_app_name_and_add_new_app_with_access(self):
		self.assertEqual(
			derive_app_name_from_repo("https://github.com/sivathees/erpnext_sri_lanka.git"),
			"ERPNext Sri Lanka",
		)
		self.assertEqual(
			derive_app_name_from_repo("https://github.com/JeeshanAakila/sl_bank_reconciliation.git"),
			"SL Bank Reconciliation",
		)
		self.assertEqual(derive_app_name_from_repo("https://github.com/org/my-cool.app/"), "My Cool App")
		self.assertEqual(parse_grant_roles(" System Manager, HR Manager , System Manager "), ["System Manager", "HR Manager"])
		self.assertEqual(parse_grant_roles(""), ["System Manager"])

		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			repo_link=" https://github.com/AfhamSathath/worksight_hrms.git ",
			app_name="",
			branch="",
		)
		doc.before_validate()
		doc.validate()
		self.assertEqual(doc.app_name, "Worksight HRMS")
		self.assertEqual(doc.branch, "main")

		# Underscore slugs format into readable App Names while title-style names are preserved
		self.assertEqual(normalize_app_name("erpnext_sri_lanka"), "ERPNext Sri Lanka")
		self.assertEqual(normalize_app_name("Payroll ERP Next"), "Payroll ERP Next")
		self.assertEqual(normalize_app_name("Payroll@1"), "Payroll@1")
		title_doc = AppInstaller(
			repo_link="https://github.com/sivathees/erpnext_sri_lanka.git",
			app_name="Payroll ERP Next",
			branch="main",
		)
		title_doc.before_validate()
		title_doc.validate()
		self.assertEqual(title_doc.app_name, "Payroll ERP Next")

		with self.assertRaises(frappe.ValidationError):
			add_new_app(
				repo_link="https://github.com/sivathees/erpnext_sri_lanka.git",
				app_name="Payroll@1",
				install_now=0,
			)

		res = add_new_app(
			repo_link="https://github.com/AfhamSathath/worksight_hrms.git",
			grant_roles="System Manager, HR Manager",
			install_now=0,
		)
		self.assertEqual(res["name"], "Worksight HRMS")
		self.assertEqual(res["status"], "Not Installed")

		# Updating existing entry and queueing install works cleanly
		res2 = add_new_app(
			repo_link="https://github.com/AfhamSathath/worksight_hrms.git",
			branch="main",
			grant_roles="System Manager, HR Manager",
			install_now=1,
		)
		self.assertEqual(res2["status"], "Installing")
		frappe.enqueue.assert_called_once()

		# Stuck Installing rejects normal enqueue, allows force_retry=1
		with self.assertRaises(frappe.ValidationError):
			enqueue_install("Worksight HRMS")
		retry_res = enqueue_install("Worksight HRMS", force_retry=1)
		self.assertEqual(retry_res["status"], "Installing")

		# grant_app_access configures access and logs result
		access_res = grant_app_access("Worksight HRMS", roles="System Manager, HR User")
		self.assertEqual(access_res["roles"], ["System Manager", "HR User"])
		self.assertIn("Configure App Access", _DOCS_DB["Worksight HRMS"].log)

	def test_version_extraction_and_sync_installed_apps(self):
		self.assertEqual(_extract_version_from_source('__version__ = "1.2.3"\n'), "1.2.3")
		self.assertEqual(_extract_version_from_source("__version__: str = '0.4.0'\n"), "0.4.0")

		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			init_dir = os.path.join(tmpdir, "apps", "sl_bank_reconciliation", "sl_bank_reconciliation")
			os.makedirs(init_dir, exist_ok=True)
			with open(os.path.join(init_dir, "__init__.py"), "w", encoding="utf-8") as fh:
				fh.write('__version__ = "1.0.5"\n')

			self.assertEqual(_read_installed_version(tmpdir, "sl_bank_reconciliation"), "1.0.5")

			frappe.local.modules["erpnext"] = types.SimpleNamespace(__version__="16.54.0")
			self.assertEqual(_read_installed_version(tmpdir, "erpnext"), "16.54.0")

			os.makedirs(os.path.join(tmpdir, "apps", "sl_bank_reconciliation", ".git"), exist_ok=True)
			frappe.local.installed_apps = ["erpnext", "sl_bank_reconciliation"]

			def fake_git(cmd, **kwargs):
				if cmd[:3] == ["git", "config", "--get"]:
					return subprocess.CompletedProcess(
						args=cmd, returncode=0, stdout="git@github.com:JeeshanAakila/erpnext_master.git\n", stderr=""
					)
				if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="main\n", stderr="")
				return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_git),
			):
				res = sync_installed_apps()

			self.assertEqual(sorted(res["created"]), ["ERPNext", "SL Bank Reconciliation"])
			self.assertEqual(_DOCS_DB["SL Bank Reconciliation"].installed_version, "1.0.5")
			self.assertEqual(
				_DOCS_DB["SL Bank Reconciliation"].repo_link,
				"https://github.com/JeeshanAakila/erpnext_master.git",
			)
			self.assertEqual(_DOCS_DB["ERPNext"].installed_version, "16.54.0")

			# Second sync updates existing docs and heals any stuck Installing record
			_DOCS_DB["SL Bank Reconciliation"].status = "Installing"
			# Also simulate a legacy lowercase underscore row to confirm auto-rename on sync
			legacy_erpnext = _DOCS_DB.pop("ERPNext")
			legacy_erpnext.name = "erpnext"
			legacy_erpnext.app_name = "erpnext"
			_DOCS_DB["erpnext"] = legacy_erpnext
			with open(os.path.join(init_dir, "__init__.py"), "w", encoding="utf-8") as fh:
				fh.write('__version__ = "1.0.6"\n')
			with patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir):
				res2 = sync_installed_apps()
			self.assertEqual(sorted(res2["updated"]), ["ERPNext", "SL Bank Reconciliation"])
			self.assertIn("ERPNext", _DOCS_DB)
			self.assertNotIn("erpnext", _DOCS_DB)
			self.assertEqual(_DOCS_DB["ERPNext"].app_name, "ERPNext")
			self.assertEqual(_DOCS_DB["SL Bank Reconciliation"].status, "Installed")
			self.assertEqual(_DOCS_DB["SL Bank Reconciliation"].installed_version, "1.0.6")

			# Re-running enqueue_install for an app already installed on site marks Installed cleanly
			_DOCS_DB["SL Bank Reconciliation"].status = "Not Installed"
			with patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir):
				already_res = enqueue_install("SL Bank Reconciliation")
			self.assertEqual(already_res["status"], "Installed")
			self.assertEqual(_DOCS_DB["SL Bank Reconciliation"].installed_version, "1.0.6")
			self.assertEqual(_DOCS_DB["SL Bank Reconciliation"].update_status, "Up to Date")

	def test_check_updates_and_hourly_scheduler_notification(self):
		if HAS_REAL_FRAPPE:
			return

		import app_installer.hooks as hooks_mod

		self.assertIn(
			"app_installer.app_installer.doctype.app_installer.app_installer.scheduled_check_updates",
			hooks_mod.scheduler_events["hourly"],
		)

		with tempfile.TemporaryDirectory() as tmpdir:
			init_dir = os.path.join(tmpdir, "apps", "sl_bank_reconciliation", "sl_bank_reconciliation")
			os.makedirs(init_dir, exist_ok=True)
			with open(os.path.join(init_dir, "__init__.py"), "w", encoding="utf-8") as fh:
				fh.write('__version__ = "0.1.0"\n')

			doc = AppInstaller(
				name="sl_bank_reconciliation",
				app_name="sl_bank_reconciliation",
				repo_link="https://github.com/JeeshanAakila/erpnext_master.git",
				branch="main",
				status="Installed",
				update_status="Unknown",
			)
			doc.save()

			def fake_git_with_update(cmd, **kwargs):
				if cmd[:2] == ["git", "fetch"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
				if cmd[:2] == ["git", "show"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='__version__ = "0.2.0"\n', stderr="")
				if cmd[:3] == ["git", "rev-list", "--count"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="3\n", stderr="")
				if cmd[:2] == ["git", "log"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="4081d8f fix routes\n", stderr="")
				return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_git_with_update),
			):
				sched = scheduled_check_updates()

			self.assertEqual(sched["checked"], 1)
			self.assertEqual(sched["notified"], ["sl_bank_reconciliation"])
			self.assertEqual(doc.update_status, "Update Available")
			self.assertEqual(doc.installed_version, "0.1.0")
			self.assertEqual(doc.available_version, "0.2.0")
			self.assertEqual(doc.commits_behind, 3)
			self.assertEqual(doc.latest_commit_summary, "4081d8f fix routes")
			self.assertEqual(len(frappe.local.notifications), 2)

			# Repeating hourly check with unchanged commit does not spam duplicate alerts
			frappe.local.notifications.clear()
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_git_with_update),
			):
				sched2 = scheduled_check_updates()
			self.assertEqual(sched2["notified"], [])
			self.assertEqual(len(frappe.local.notifications), 0)

			# Up to date case
			def fake_git_up_to_date(cmd, **kwargs):
				if cmd[:2] == ["git", "show"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='__version__ = "0.1.0"\n', stderr="")
				if cmd[:3] == ["git", "rev-list", "--count"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="0\n", stderr="")
				return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="abc123 init\n", stderr="")

			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_git_up_to_date),
			):
				res = check_updates("sl_bank_reconciliation")
			self.assertEqual(res["update_status"], "Up to Date")
			self.assertEqual(doc.commits_behind, 0)

	def test_enqueue_update_and_run_update_job(self):
		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			init_dir = os.path.join(tmpdir, "apps", "sl_bank_reconciliation", "sl_bank_reconciliation")
			os.makedirs(init_dir, exist_ok=True)
			with open(os.path.join(init_dir, "__init__.py"), "w", encoding="utf-8") as fh:
				fh.write('__version__ = "0.2.0"\n')

			doc = AppInstaller(
				name="sl_bank_reconciliation",
				app_name="sl_bank_reconciliation",
				repo_link="https://github.com/JeeshanAakila/erpnext_master.git",
				branch="main",
				status="Installed",
				update_status="Update Available",
				commits_behind=2,
			)
			doc.save()

			queued = enqueue_update("sl_bank_reconciliation")
			self.assertEqual(queued["update_status"], "Updating")
			frappe.enqueue.assert_called_once()

			# Busy state blocks concurrent update/install/uninstall
			with self.assertRaises(frappe.ValidationError):
				enqueue_update("sl_bank_reconciliation")
			with self.assertRaises(frappe.ValidationError):
				enqueue_install("sl_bank_reconciliation")
			with self.assertRaises(frappe.ValidationError):
				enqueue_uninstall("sl_bank_reconciliation")

			ok_res = subprocess.CompletedProcess(args=["cmd"], returncode=0, stdout="OK\n", stderr="")
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=ok_res) as mock_run,
			):
				_run_update_job("sl_bank_reconciliation")

			self.assertEqual(doc.status, "Installed")
			self.assertEqual(doc.update_status, "Up to Date")
			self.assertEqual(doc.commits_behind, 0)
			self.assertEqual(doc.installed_version, "0.2.0")
			self.assertEqual(doc.available_version, "0.2.0")
			self.assertEqual(mock_run.call_count, 7)
			cmds = [c.args[0] for c in mock_run.call_args_list]
			self.assertIn("backup", cmds[0])
			self.assertEqual(cmds[1], ["git", "fetch", "origin", "main"])
			self.assertEqual(cmds[2], ["git", "pull", "--ff-only", "origin", "main"])
			self.assertIn("migrate", cmds[3])
			self.assertEqual(cmds[4][-3:], ["build", "--app", "sl_bank_reconciliation"])
			self.assertIn("clear-cache", cmds[5])
			self.assertEqual(cmds[6][-1], "restart")

	def test_protected_core_apps_cannot_be_uninstalled_and_uninstall_job(self):
		self.assertEqual(
			PROTECTED_CORE_APPS,
			frozenset({"frappe", "erpnext", "hrms", "payments", "webshop", "app_installer"}),
		)
		for core_app in PROTECTED_CORE_APPS:
			self.assertTrue(is_protected_core_app(core_app))
			self.assertTrue(is_protected_core_app(core_app.replace("_", " ").capitalize()))
		self.assertFalse(is_protected_core_app("sl_bank_reconciliation"))

		if HAS_REAL_FRAPPE:
			return

		for core_app in PROTECTED_CORE_APPS:
			doc = AppInstaller(
				name=core_app,
				app_name=core_app,
				repo_link="https://github.com/frappe/{0}.git".format(core_app),
				branch="main",
				status="Installed",
			)
			doc.save()
			with self.assertRaises(frappe.ValidationError):
				enqueue_uninstall(core_app)

		custom_doc = AppInstaller(
			name="sl_bank_reconciliation",
			app_name="sl_bank_reconciliation",
			repo_link="https://github.com/JeeshanAakila/erpnext_master.git",
			branch="main",
			status="Installed",
			installed_version="0.2.0",
			available_version="0.2.0",
			update_status="Up to Date",
			commits_behind=0,
			last_checked="2026-12-09 10:00:00",
			latest_commit_summary="4081d8f fix",
		)
		custom_doc.save()

		frappe.local.installed_apps = ["frappe", "erpnext", "sl_bank_reconciliation"]

		queued = enqueue_uninstall("sl_bank_reconciliation", remove_from_bench=1)
		self.assertEqual(queued["status"], "Uninstalling")
		frappe.enqueue.assert_called_once()

		ok_res = subprocess.CompletedProcess(args=["cmd"], returncode=0, stdout="OK\n", stderr="")
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=ok_res) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=True),
		):
			_run_uninstall_job("sl_bank_reconciliation", remove_from_bench=1)

		self.assertNotIn("sl_bank_reconciliation", _DOCS_DB)
		cmds = [c.args[0] for c in mock_run.call_args_list]
		self.assertEqual(len(cmds), 5)
		self.assertIn("backup", cmds[0])
		self.assertEqual(cmds[1][-3:], ["uninstall-app", "sl_bank_reconciliation", "--yes"])
		self.assertEqual(cmds[2][-2:], ["remove-app", "sl_bank_reconciliation"])
		self.assertEqual(mock_run.call_args_list[2].kwargs.get("input"), "y\n")
		self.assertIn("clear-cache", cmds[3])
		self.assertEqual(cmds[4][-1], "restart")

		# Failed entry whose app is already absent from site & bench still cleans up cleanly
		failed_doc = AppInstaller(
			name="erpnext_sri_lanka",
			app_name="erpnext_sri_lanka",
			repo_link="https://github.com/sivathees/erpnext_sri_lanka.git",
			branch="main",
			status="Failed",
		)
		failed_doc.save()
		frappe.local.installed_apps = ["frappe", "erpnext"]
		enqueue_uninstall("erpnext_sri_lanka")
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=ok_res) as mock_run2,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=False),
		):
			_run_uninstall_job("erpnext_sri_lanka", remove_from_bench=1)
		self.assertNotIn("erpnext_sri_lanka", _DOCS_DB)
		self.assertEqual(mock_run2.call_count, 3)

		# If uninstall-app succeeds (with --force retry) and remove-app returns non-zero (e.g. another site uses app),
		# the site uninstall still completes and removes the App Installer record cleanly.
		partial_doc = AppInstaller(
			name="erpnext_sri_lanka",
			app_name="erpnext_sri_lanka",
			repo_link="https://github.com/sivathees/erpnext_sri_lanka.git",
			branch="main",
			status="Failed",
		)
		partial_doc.save()
		frappe.local.installed_apps = ["frappe", "erpnext", "erpnext_sri_lanka"]

		def fake_uninstall_force_and_busy_bench(cmd, **kwargs):
			if "uninstall-app" in cmd and "--force" not in cmd:
				return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="needs force")
			if "remove-app" in cmd:
				return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="installed on flow-server")
			return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="OK\n", stderr="")

		enqueue_uninstall("erpnext_sri_lanka")
		with (
			patch(
				"app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run",
				side_effect=fake_uninstall_force_and_busy_bench,
			) as mock_run3,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=True),
		):
			_run_uninstall_job("erpnext_sri_lanka", remove_from_bench=1)
		self.assertNotIn("erpnext_sri_lanka", _DOCS_DB)
		self.assertEqual(mock_run3.call_count, 6)

		# Verify _cleanup_app_bench_files removes apps.txt entry and leftover folder cleanly
		with tempfile.TemporaryDirectory() as tmpdir:
			sites_dir = os.path.join(tmpdir, "sites")
			app_dir = os.path.join(tmpdir, "apps", "erpnext_sri_lanka")
			os.makedirs(sites_dir, exist_ok=True)
			os.makedirs(app_dir, exist_ok=True)
			with open(os.path.join(sites_dir, "apps.txt"), "w", encoding="utf-8") as fh:
				fh.write("frappe\nerpnext\nerpnext_sri_lanka\n")
			with open(os.path.join(app_dir, "dummy.txt"), "w", encoding="utf-8") as fh:
				fh.write("x")

			cleanup_doc = AppInstaller(
				name="erpnext_sri_lanka",
				app_name="erpnext_sri_lanka",
				repo_link="https://github.com/sivathees/erpnext_sri_lanka.git",
				branch="main",
				status="Failed",
			)
			cleanup_doc.save()
			frappe.local.installed_apps = ["frappe", "erpnext"]
			enqueue_uninstall("erpnext_sri_lanka")
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch(
					"app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run",
					return_value=subprocess.CompletedProcess(args=["cmd"], returncode=1, stdout="", stderr="remove-app err"),
				) as mock_run4,
			):
				# First step (backup) succeeds so rest of cleanup proceeds
				mock_run4.side_effect = [
					subprocess.CompletedProcess(args=["backup"], returncode=0, stdout="ok", stderr=""),
					subprocess.CompletedProcess(args=["remove-app"], returncode=1, stdout="", stderr="busy"),
					subprocess.CompletedProcess(args=["clear-cache"], returncode=0, stdout="ok", stderr=""),
				]
				_run_uninstall_job("erpnext_sri_lanka", remove_from_bench=1)

			self.assertNotIn("erpnext_sri_lanka", _DOCS_DB)
			self.assertFalse(os.path.isdir(app_dir))
			with open(os.path.join(sites_dir, "apps.txt"), encoding="utf-8") as fh:
				self.assertEqual(fh.read(), "frappe\nerpnext\n")

	def test_check_updates_fetch_head_fallback_and_list_view_columns(self):
		import json

		json_path = os.path.join(os.path.dirname(__file__), "app_installer.json")
		with open(json_path, encoding="utf-8") as fh:
			meta = json.load(fh)
		self.assertEqual(meta.get("title_field"), "app_name")
		list_fields = [f["fieldname"] for f in meta["fields"] if f.get("in_list_view")]
		self.assertEqual(
			set(list_fields),
			{"app_name", "status", "installed_version", "available_version"},
		)

		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			init_dir = os.path.join(tmpdir, "apps", "hrms", "hrms")
			os.makedirs(init_dir, exist_ok=True)
			with open(os.path.join(init_dir, "__init__.py"), "w", encoding="utf-8") as fh:
				fh.write('__version__ = "16.60.2"\n')

			doc = AppInstaller(
				name="hrms",
				app_name="hrms",
				repo_link="https://github.com/frappe/hrms.git",
				branch="version-16",
				status="Installed",
				update_status="Unknown",
			)
			doc.save()

			def fake_single_branch_git(cmd, **kwargs):
				if cmd[:2] == ["git", "fetch"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
				if cmd == ["git", "rev-parse", "--verify", "origin/version-16"]:
					return subprocess.CompletedProcess(args=cmd, returncode=128, stdout="", stderr="not found")
				if cmd == ["git", "rev-parse", "--verify", "FETCH_HEAD"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="deadbeef\n", stderr="")
				if cmd == ["git", "show", "FETCH_HEAD:hrms/__init__.py"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='__version__ = "16.61.0"\n', stderr="")
				if cmd == ["git", "rev-list", "--count", "HEAD..FETCH_HEAD"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="4\n", stderr="")
				if cmd == ["git", "log", "-1", "--format=%h %s", "FETCH_HEAD"]:
					return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="deadbee release 16.61.0\n", stderr="")
				return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_single_branch_git),
			):
				res = check_updates("hrms")

			self.assertEqual(res["installed_version"], "16.60.2")
			self.assertEqual(res["available_version"], "16.61.0")
			self.assertEqual(res["commits_behind"], 4)
			self.assertEqual(res["update_status"], "Update Available")

	def test_reload_web_server_touches_app_py_safely(self):
		with tempfile.TemporaryDirectory() as tmpdir:
			app_py = os.path.join(tmpdir, "apps", "frappe", "frappe", "app.py")
			os.makedirs(os.path.dirname(app_py), exist_ok=True)
			with open(app_py, "w", encoding="utf-8") as fh:
				fh.write("# app.py\n")
			os.utime(app_py, (1000.0, 1000.0))

			# Even when bench restart exits 0 as a no-op (dev bench start), app.py is touched
			noop_res = subprocess.CompletedProcess(args=["bench", "restart"], returncode=0, stdout="", stderr="")
			with patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=noop_res):
				_reload_web_server(tmpdir, "bench")
			self.assertGreater(os.stat(app_py).st_mtime, 1000.0)

			# Errors in bench restart are swallowed safely and still touch app.py
			os.utime(app_py, (1000.0, 1000.0))
			with patch(
				"app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run",
				side_effect=RuntimeError("supervisor unavailable"),
			):
				_reload_web_server(tmpdir, "bench")
			self.assertGreater(os.stat(app_py).st_mtime, 1000.0)

			# Direct _touch_dev_web_reloader also updates mtime without running bench restart
			os.utime(app_py, (1000.0, 1000.0))
			_touch_dev_web_reloader(tmpdir)
			self.assertGreater(os.stat(app_py).st_mtime, 1000.0)

	def test_run_install_job_reloads_dev_web_server_before_install_app(self):
		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			app_py = os.path.join(tmpdir, "apps", "frappe", "frappe", "app.py")
			os.makedirs(os.path.dirname(app_py), exist_ok=True)
			with open(app_py, "w", encoding="utf-8") as fh:
				fh.write("# app.py\n")
			os.utime(app_py, (1000.0, 1000.0))

			os.makedirs(os.path.join(tmpdir, "sites"), exist_ok=True)
			app_dir = os.path.join(tmpdir, "apps", "telegram_approvals_alerts")
			os.makedirs(app_dir, exist_ok=True)

			doc = AppInstaller(
				name="Telegram Approvals Alerts",
				app_name="Telegram Approvals Alerts",
				repo_link="https://github.com/example/telegram_approvals_alerts.git",
				branch="main",
				status="Not Installed",
			)
			doc.save()
			enqueue_install("Telegram Approvals Alerts")

			observed_events = []

			def fake_run(cmd, **kwargs):
				if isinstance(cmd, list) and "install-app" in cmd:
					observed_events.append(("install-app", os.stat(app_py).st_mtime))
				return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_run),
			):
				_run_install_job("Telegram Approvals Alerts")

			self.assertTrue(observed_events, "Expected install-app command to run")
			self.assertGreater(observed_events[0][1], 1000.0)


if __name__ == "__main__":
	unittest.main(verbosity=2)
