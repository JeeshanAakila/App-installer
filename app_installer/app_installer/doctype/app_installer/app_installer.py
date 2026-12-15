from __future__ import annotations

import ast
import datetime
import importlib
import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_bench_path

APP_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9 ]*\Z")
MODULE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\Z")
APP_NAME_INPUT_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_ ]*\Z")
_LEGACY_APP_NAME_PATTERN = MODULE_NAME_PATTERN
KNOWN_DISPLAY_TOKENS = {
	"erpnext": "ERPNext",
	"erp": "ERP",
	"sl": "SL",
	"hrms": "HRMS",
	"hr": "HR",
	"crm": "CRM",
	"pos": "POS",
	"api": "API",
	"ui": "UI",
	"ai": "AI",
}
GITHUB_URL_PATTERN = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?\Z")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9_./-]+\Z")
PROTECTED_CORE_APPS = frozenset({"frappe", "erpnext", "hrms", "payments", "webshop", "app_installer"})
CORE_APP_REPOS = {
	"frappe": "https://github.com/frappe/frappe.git",
	"erpnext": "https://github.com/frappe/erpnext.git",
	"hrms": "https://github.com/frappe/hrms.git",
	"payments": "https://github.com/frappe/payments.git",
	"webshop": "https://github.com/frappe/webshop.git",
	"app_installer": "https://github.com/JeeshanAakila/App-installer.git",
}


def format_app_display_name(value: Optional[str]) -> str:
	"""Format an app or repo name into a clean human-readable title (e.g. erpnext_sri_lanka -> ERPNext Sri Lanka)."""
	cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", (value or "").strip()).strip()
	if not cleaned or not cleaned[0].isalpha():
		return ""
	words: List[str] = []
	for word in cleaned.split():
		lower = word.lower()
		if lower in KNOWN_DISPLAY_TOKENS:
			words.append(KNOWN_DISPLAY_TOKENS[lower])
		elif word.islower():
			words.append(word[0].upper() + word[1:])
		else:
			words.append(word)
	return " ".join(words)


def _to_module_slug(value: Optional[str]) -> str:
	"""Convert a display App Name or repo segment into a lowercase underscore Python module slug."""
	return re.sub(r"[^a-z0-9]+", "_", (value or "").strip().lower()).strip("_")


def normalize_app_name(value: Optional[str]) -> str:
	"""Preserve clean display App Name or convert underscore slugs (e.g. erpnext_sri_lanka -> ERPNext Sri Lanka)."""
	raw = (value or "").strip()
	if "_" in raw and APP_NAME_INPUT_PATTERN.match(raw):
		formatted = format_app_display_name(raw)
		if APP_NAME_PATTERN.match(formatted):
			return formatted
	return raw


def _derive_repo_slug(repo_link: Optional[str]) -> str:
	"""Extract a lowercase underscore module slug from a GitHub repository URL."""
	raw = (repo_link or "").strip().rstrip("/")
	if not raw or "/" not in raw:
		return ""
	repo_part = raw.rsplit("/", 1)[-1]
	if repo_part.endswith(".git"):
		repo_part = repo_part[:-4]
	slug = _to_module_slug(repo_part)
	return slug if slug and slug[0].isalpha() else ""


def _resolve_module_name(
	app_name: Optional[str],
	repo_link: Optional[str] = None,
	bench_dir: Optional[str] = None,
) -> str:
	"""Resolve the underlying bench/Python module name for an App Installer entry."""
	name_slug = _to_module_slug(app_name)
	repo_slug = _derive_repo_slug(repo_link)

	if bench_dir:
		if name_slug and os.path.isdir(os.path.join(bench_dir, "apps", name_slug)):
			return name_slug
		if repo_slug and os.path.isdir(os.path.join(bench_dir, "apps", repo_slug)):
			return repo_slug

	installed = set(frappe.get_installed_apps() or []) if hasattr(frappe, "get_installed_apps") else set()
	if name_slug and name_slug in installed:
		return name_slug
	if repo_slug and repo_slug in installed:
		return repo_slug
	return name_slug or repo_slug


def is_protected_core_app(app_name: Optional[str]) -> bool:
	"""Return True if app_name corresponds to a protected core/framework app."""
	return _to_module_slug(app_name) in PROTECTED_CORE_APPS


def _now_timestamp() -> str:
	"""Return current timestamp string across real Frappe and lightweight stubs."""
	now_fn = getattr(getattr(frappe, "utils", None), "now_datetime", None)
	if callable(now_fn):
		try:
			return str(now_fn())
		except Exception:
			pass
	return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _extract_version_from_source(source: str) -> str:
	"""Safely extract __version__ from Python __init__.py source without importing it."""
	if not source:
		return ""
	try:
		tree = ast.parse(source)
		for node in tree.body:
			value_node = None
			if isinstance(node, ast.Assign):
				for target in node.targets:
					if isinstance(target, ast.Name) and target.id == "__version__":
						value_node = node.value
						break
			elif isinstance(node, ast.AnnAssign):
				if isinstance(node.target, ast.Name) and node.target.id == "__version__":
					value_node = node.value
			if value_node is not None:
				val = ast.literal_eval(value_node)
				if val is not None:
					return str(val).strip()
	except Exception:
		pass

	match = re.search(
		r"""^__version__\s*(?::[^=]+)?=\s*['"]([^'"]+)['"]""",
		source,
		re.MULTILINE,
	)
	return match.group(1).strip() if match else ""


def _read_installed_version(bench_dir: str, app_name: str) -> str:
	"""Read installed __version__ from apps/<app>/<app>/__init__.py, falling back to module import."""
	init_path = os.path.join(bench_dir, "apps", app_name, app_name, "__init__.py")
	if os.path.isfile(init_path):
		try:
			with open(init_path, encoding="utf-8") as fh:
				ver = _extract_version_from_source(fh.read())
			if ver:
				return ver
		except Exception:
			pass

	get_module = getattr(frappe, "get_module", None)
	if callable(get_module):
		try:
			mod = get_module(app_name)
			ver = getattr(mod, "__version__", None)
			if ver:
				return str(ver).strip()
		except Exception:
			pass

	try:
		mod = importlib.import_module(app_name)
		ver = getattr(mod, "__version__", None)
		if ver:
			return str(ver).strip()
	except Exception:
		pass
	return ""


def _normalize_github_url(raw_url: str) -> str:
	"""Normalize SSH or HTTP GitHub remote URLs into HTTPS form accepted by validation."""
	url = (raw_url or "").strip()
	if not url:
		return ""
	if url.startswith("git@github.com:"):
		path = _strip_prefix(url, "git@github.com:").lstrip("/")
		url = "https://github.com/{0}".format(path)
	elif url.startswith("ssh://git@github.com/"):
		path = _strip_prefix(url, "ssh://git@github.com/").lstrip("/")
		url = "https://github.com/{0}".format(path)
	elif url.startswith("http://github.com/"):
		url = "https://github.com/{0}".format(_strip_prefix(url, "http://github.com/"))
	return url


def _detect_git_repo_and_branch(bench_dir: str, app_name: str) -> tuple:
	"""Best-effort detection of (repo_link, branch) from an app's git checkout."""
	app_path = os.path.join(bench_dir, "apps", app_name)
	repo_link = ""
	branch = "main"
	if os.path.isdir(os.path.join(app_path, ".git")):
		remote_res = subprocess.run(
			["git", "config", "--get", "remote.origin.url"],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=15,
		)
		if remote_res.returncode == 0:
			repo_link = _normalize_github_url(remote_res.stdout)

		branch_res = subprocess.run(
			["git", "rev-parse", "--abbrev-ref", "HEAD"],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=15,
		)
		if branch_res.returncode == 0:
			cand = (branch_res.stdout or "").strip()
			if cand and cand != "HEAD" and ".." not in cand and BRANCH_PATTERN.match(cand):
				branch = cand
			elif cand == "HEAD":
				sym_res = subprocess.run(
					["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
					cwd=app_path,
					capture_output=True,
					text=True,
					check=False,
					timeout=15,
				)
				if sym_res.returncode == 0:
					sym = _strip_prefix((sym_res.stdout or "").strip(), "origin/")
					if sym and ".." not in sym and BRANCH_PATTERN.match(sym):
						branch = sym
				elif app_name in ("frappe", "erpnext", "hrms", "payments", "webshop"):
					branch = _get_frappe_major_branch() or "main"

	if not GITHUB_URL_PATTERN.match(repo_link):
		repo_link = CORE_APP_REPOS.get(app_name, "")
	return repo_link, branch


def _strip_prefix(value: str, prefix: str) -> str:
	"""Strip prefix compatibly across Python 3.8+."""
	return value[len(prefix) :] if value.startswith(prefix) else value


def derive_app_name_from_repo(repo_link: str | None) -> str:
	"""Derive a human-readable App Name (e.g. ERPNext Sri Lanka) from a GitHub URL."""
	raw = (repo_link or "").strip().rstrip("/")
	if not raw or "/" not in raw:
		return ""
	repo_part = raw.rsplit("/", 1)[-1]
	if repo_part.endswith(".git"):
		repo_part = repo_part[:-4]
	return format_app_display_name(repo_part)


def parse_grant_roles(grant_roles: str | None) -> list[str]:
	"""Parse comma/newline-separated role names, defaulting to System Manager."""
	roles: list[str] = []
	for token in re.split(r"[,\n]+", grant_roles or ""):
		role = token.strip()
		if role and role not in roles:
			roles.append(role)
	return roles or ["System Manager"]


def _require_app_installer_access(ptype: str = "write") -> None:
	"""Enforce App Installer access for Administrators, System Managers, or authorized roles."""
	roles = frappe.get_roles() or []
	if "Administrator" in roles or "System Manager" in roles:
		return
	has_perm = getattr(frappe, "has_permission", None)
	if callable(has_perm) and has_perm("App Installer", ptype):
		return
	frappe.only_for("System Manager")


def validate_app_installer_inputs(
	app_name: str | None,
	repo_link: str | None,
	branch: str | None,
	allow_legacy_app_name: bool = False,
) -> None:
	"""Validate app_name, GitHub HTTPS repo_link, and git branch against strict allowlists."""
	app_val = app_name or ""
	if not APP_NAME_PATTERN.match(app_val):
		is_legacy = bool(allow_legacy_app_name and _LEGACY_APP_NAME_PATTERN.match(app_val))
		if not is_legacy:
			frappe.throw(
				_(
					"App Name must start with a letter and contain only letters, digits, and spaces (no underscores or special characters)."
				)
			)

	repo_val = repo_link or ""
	if not GITHUB_URL_PATTERN.match(repo_val):
		frappe.throw(
			_("Repository link must be a valid HTTPS GitHub URL (e.g. https://github.com/owner/repo.git).")
		)
	repo_path = _strip_prefix(repo_val, "https://github.com/").rstrip("/")
	owner_part, repo_part = repo_path.split("/", 1)
	if owner_part in (".", "..") or repo_part in (".", "..", ".git", "..git") or ".." in (owner_part, repo_part):
		frappe.throw(_("Repository owner and name cannot contain path traversal segments."))

	branch_val = branch or ""
	if ".." in branch_val or not BRANCH_PATTERN.match(branch_val):
		frappe.throw(
			_("Branch must contain only letters, digits, '.', '_', '/', or '-', and cannot contain '..'.")
		)


class AppInstaller(Document):
	"""DocType representing a standalone GitHub Frappe app to install via bench."""

	def autoname(self):
		# Frappe blocks a doc name equal to its DocType name ("App Installer").
		if (self.app_name or "").strip().lower() == "app installer":
			self.name = "app-installer"

	def before_validate(self):
		self.repo_link = (self.repo_link or "").strip()
		self.app_name = (self.app_name or "").strip()
		self.branch = (self.branch or "").strip() or "main"
		is_unsaved = not getattr(self, "name", None) or (
			callable(getattr(self, "is_new", None)) and self.is_new()
		)
		if is_unsaved and self.app_name:
			self.app_name = normalize_app_name(self.app_name)
		if not self.app_name and self.repo_link:
			derived = derive_app_name_from_repo(self.repo_link)
			if derived:
				self.app_name = derived

	def validate(self):
		validate_app_installer_inputs(self.app_name, self.repo_link, self.branch)


def _apply_app_access(app_name: str, grant_roles: str | None = None) -> dict:
	"""Unblock installed app modules and sync Desk Workspace/Icon roles for authorized roles."""
	target_roles = parse_grant_roles(grant_roles)
	summary = {
		"roles": target_roles,
		"modules": [],
		"unblocked_users": 0,
		"updated_workspaces": 0,
		"updated_icons": 0,
	}
	if not hasattr(frappe, "get_all") or not hasattr(frappe, "db") or not hasattr(frappe.db, "exists"):
		return summary

	valid_roles = [r for r in target_roles if frappe.db.exists("Role", r)]
	summary["roles"] = valid_roles
	if not valid_roles:
		return summary

	modules = frappe.get_all("Module Def", filters={"app_name": app_name}, pluck="name") or []
	summary["modules"] = list(modules)

	if modules:
		role_users = frappe.get_all(
			"Has Role",
			filters={"parenttype": "User", "role": ["in", valid_roles]},
			pluck="parent",
		)
		target_users = sorted(set(role_users or []))
		if target_users and frappe.db.exists("DocType", "Block Module"):
			blocked_rows = frappe.get_all(
				"Block Module",
				filters={"parent": ["in", target_users], "module": ["in", modules]},
				fields=["name", "parent"],
			)
			if blocked_rows:
				frappe.db.delete("Block Module", {"name": ["in", [r["name"] for r in blocked_rows]]})
				summary["unblocked_users"] = len({r["parent"] for r in blocked_rows})

		if frappe.db.exists("DocType", "Workspace"):
			workspaces = frappe.get_all(
				"Workspace",
				filters={"module": ["in", modules], "public": 1},
				pluck="name",
			)
			for ws_name in workspaces or []:
				ws_doc = frappe.get_doc("Workspace", ws_name)
				changed = False
				if getattr(ws_doc, "is_hidden", 0):
					ws_doc.is_hidden = 0
					changed = True
				existing_roles = {r.role for r in (getattr(ws_doc, "roles", None) or [])}
				if existing_roles:
					for role in valid_roles:
						if role not in existing_roles:
							ws_doc.append("roles", {"role": role})
							changed = True
				if changed:
					ws_doc.save(ignore_permissions=True)
					summary["updated_workspaces"] += 1

	if frappe.db.exists("DocType", "Desktop Icon"):
		icons = frappe.get_all("Desktop Icon", filters={"app": app_name}, fields=["name", "app", "icon_type"])
		for row in icons or []:
			icon_doc = frappe.get_doc("Desktop Icon", row["name"])
			changed = False
			if getattr(icon_doc, "hidden", 0) and getattr(icon_doc, "icon_type", "") != "App":
				icon_doc.hidden = 0
				changed = True
			existing_roles = {r.role for r in (getattr(icon_doc, "roles", None) or [])}
			if existing_roles:
				for role in valid_roles:
					if role not in existing_roles:
						icon_doc.append("roles", {"role": role})
						changed = True
			if changed:
				icon_doc.save(ignore_permissions=True)
				summary["updated_icons"] += 1

	if hasattr(frappe, "clear_cache"):
		frappe.clear_cache()
	frappe.db.commit()
	return summary


@frappe.whitelist(methods=["POST"])
def add_new_app(
	repo_link: str,
	app_name: str | None = None,
	branch: str | None = None,
	grant_roles: str | None = None,
	install_now: int | bool = 1,
) -> dict:
	"""Create or update an App Installer entry and optionally queue installation."""
	_require_app_installer_access("create")

	clean_repo = (repo_link or "").strip()
	raw_app = (app_name or "").strip()
	clean_app = normalize_app_name(raw_app) if raw_app else derive_app_name_from_repo(clean_repo)
	clean_branch = (branch or "").strip() or "main"
	clean_roles = (grant_roles or "").strip() or "System Manager"
	validate_app_installer_inputs(clean_app, clean_repo, clean_branch)

	db_exists = getattr(getattr(frappe, "db", None), "exists", None)
	existing = bool(db_exists("App Installer", clean_app)) if callable(db_exists) else False
	if existing:
		doc = frappe.get_doc("App Installer", clean_app)
		doc.check_permission("write")
		_check_busy_state(doc)
		doc.repo_link = clean_repo
		doc.branch = clean_branch
		doc.grant_roles = clean_roles
		doc.save()
	else:
		doc = frappe.get_doc(
			{
				"doctype": "App Installer",
				"app_name": clean_app,
				"repo_link": clean_repo,
				"branch": clean_branch,
				"grant_roles": clean_roles,
				"status": "Not Installed",
			}
		)
		doc.check_permission("create")
		if hasattr(doc, "insert"):
			doc.insert()
		else:
			doc.save()

	frappe.db.commit()
	if int(install_now or 0):
		return enqueue_install(doc.name)
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def grant_app_access(name: str, roles: str | None = None) -> dict:
	"""Grant Desk & module access for an installed app to configured roles."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if roles is not None:
		doc.grant_roles = (roles or "").strip() or "System Manager"
		doc.save()

	module_name = _resolve_module_name(doc.app_name, getattr(doc, "repo_link", None), get_bench_path())
	summary = _apply_app_access(module_name, getattr(doc, "grant_roles", None))
	access_log = (
		f"=== Configure App Access ===\n"
		f"Roles: {', '.join(summary['roles']) or 'None matched'}\n"
		f"Modules: {', '.join(summary['modules']) or 'None'}\n"
		f"Users unblocked: {summary['unblocked_users']}, "
		f"Workspaces updated: {summary['updated_workspaces']}, "
		f"Desktop Icons updated: {summary['updated_icons']}"
	)
	existing_log = (doc.log or "").strip()
	doc.db_set("log", f"{existing_log}\n\n{access_log}" if existing_log else access_log)
	frappe.db.commit()
	return summary


@frappe.whitelist(methods=["POST"])
def enqueue_install(name: str, force_retry: int | bool = 0) -> dict:
	"""Queue a long background job to install the requested GitHub Frappe app."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if hasattr(doc, "before_validate"):
		doc.before_validate()
	validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch)

	if doc.status in ("Installing", "Uninstalling") and not int(force_retry or 0):
		frappe.throw(_("Action is already in progress for {0} ({1}).").format(doc.name, doc.status))
	if getattr(doc, "update_status", None) == "Updating":
		frappe.throw(_("Update is already in progress for {0}.").format(doc.name))

	bench_dir = get_bench_path()
	module_name = _resolve_module_name(doc.app_name, getattr(doc, "repo_link", None), bench_dir)
	installed_apps = set(frappe.get_installed_apps() or []) if hasattr(frappe, "get_installed_apps") else set()
	app_path = os.path.join(bench_dir, "apps", module_name) if module_name else ""
	if module_name and module_name in installed_apps and app_path and os.path.isdir(app_path):
		_ensure_app_in_apps_txt(bench_dir, module_name)
		_apply_app_access(module_name, getattr(doc, "grant_roles", None))
		installed_ver = _read_installed_version(bench_dir, module_name)
		doc.status = "Installed"
		doc.installed_version = installed_ver
		doc.available_version = installed_ver
		doc.commits_behind = 0
		doc.update_status = "Up to Date"
		doc.last_checked = _now_timestamp()
		doc.log = "App '{0}' is already installed on this site; synced status and access.\n".format(module_name)
		doc.save()
		frappe.db.commit()
		return {"name": doc.name, "status": doc.status}

	doc.status = "Installing"
	doc.log = "Queued installation...\n"
	doc.save()
	frappe.db.commit()

	frappe.enqueue(
		"app_installer.app_installer.doctype.app_installer.app_installer._run_install_job",
		queue="long",
		timeout=1800,
		app_doc_name=doc.name,
	)
	return {"name": doc.name, "status": doc.status}


def _check_busy_state(doc) -> None:
	"""Throw if any background install/update/uninstall job is currently active on doc."""
	if getattr(doc, "status", None) in ("Installing", "Uninstalling"):
		frappe.throw(_("Operation '{0}' is already in progress for {1}.").format(doc.status, doc.name))
	if getattr(doc, "update_status", None) == "Updating":
		frappe.throw(_("Update is already in progress for {0}.").format(doc.name))


@frappe.whitelist(methods=["POST"])
def sync_installed_apps() -> Dict[str, object]:
	"""Scan frappe.get_installed_apps() and create/update App Installer version records."""
	_require_app_installer_access("write")
	bench_dir = get_bench_path()
	installed_apps = list(frappe.get_installed_apps() or [])
	created: List[str] = []
	updated: List[str] = []
	skipped: List[str] = []

	existing_rows = (
		list(frappe.get_all("App Installer", fields=["name", "app_name", "repo_link"]) or [])
		if hasattr(frappe, "get_all")
		else []
	)
	exact_names: Dict[str, str] = {}
	lower_names: Dict[str, str] = {}
	by_module: Dict[str, str] = {}
	for row in existing_rows:
		r_name = row.get("name") if isinstance(row, dict) else getattr(row, "name", None)
		r_app = row.get("app_name") if isinstance(row, dict) else getattr(row, "app_name", None)
		r_repo = row.get("repo_link") if isinstance(row, dict) else getattr(row, "repo_link", None)
		if not r_name:
			continue
		exact_names[r_name] = r_name
		lower_names.setdefault(r_name.lower(), r_name)
		resolved_mod = _resolve_module_name(r_app or r_name, r_repo, bench_dir)
		if resolved_mod:
			by_module.setdefault(resolved_mod, r_name)

	for module_name in installed_apps:
		if not MODULE_NAME_PATTERN.match(module_name or ""):
			skipped.append(module_name)
			continue

		display_name = format_app_display_name(module_name)
		if not display_name or not APP_NAME_PATTERN.match(display_name):
			skipped.append(module_name)
			continue

		installed_ver = _read_installed_version(bench_dir, module_name)
		old_display_name = module_name.replace("_", " ").strip().capitalize()
		target_name = (
			exact_names.get(display_name)
			or exact_names.get(old_display_name)
			or exact_names.get(module_name)
			or lower_names.get(display_name.lower())
			or lower_names.get(module_name.lower())
			or by_module.get(module_name)
		)

		if target_name:
			doc = frappe.get_doc("App Installer", target_name)
			doc.check_permission("write")
			if doc.status != "Uninstalling" and getattr(doc, "update_status", None) != "Updating":
				should_rename = doc.name != display_name and (
					"_" in doc.name
					or doc.name == old_display_name
					or doc.name.lower() == display_name.lower()
					or doc.name.lower() == module_name.lower()
				)
				if should_rename and hasattr(frappe, "rename_doc"):
					rename_target = "app-installer" if display_name.lower() == "app installer" else display_name
					if doc.name != rename_target:
						try:
							renamed = frappe.rename_doc(
								"App Installer",
								doc.name,
								rename_target,
								force=True,
								merge=False,
							)
							doc = frappe.get_doc("App Installer", renamed or rename_target)
						except Exception:
							pass
				if doc.app_name != display_name:
					doc.db_set("app_name", display_name)
				_ensure_app_in_apps_txt(bench_dir, module_name)
				doc.db_set("status", "Installed")
				doc.db_set("installed_version", installed_ver)
				if not getattr(doc, "update_status", None):
					doc.db_set("update_status", "Unknown")
			updated.append(doc.name)
		else:
			repo_link, branch = _detect_git_repo_and_branch(bench_dir, module_name)
			if not repo_link or not GITHUB_URL_PATTERN.match(repo_link):
				skipped.append(module_name)
				continue
			doc = frappe.get_doc(
				{
					"doctype": "App Installer",
					"app_name": display_name,
					"repo_link": repo_link,
					"branch": branch,
					"grant_roles": "System Manager",
					"status": "Installed",
					"installed_version": installed_ver,
					"update_status": "Unknown",
					"commits_behind": 0,
				}
			)
			doc.check_permission("create")
			if hasattr(doc, "insert"):
				doc.insert()
			else:
				doc.save()
			created.append(display_name)

	frappe.db.commit()
	return {
		"created": created,
		"updated": updated,
		"skipped": skipped,
		"total": len(installed_apps),
	}


def _resolve_remote_ref(app_path: str, branch: str) -> str:
	"""Resolve origin/<branch> or fall back to FETCH_HEAD for single-branch or tag clones."""
	origin_ref = "origin/{0}".format(branch)
	verify_origin = subprocess.run(
		["git", "rev-parse", "--verify", origin_ref],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=15,
	)
	if verify_origin.returncode == 0:
		return origin_ref

	verify_fetch = subprocess.run(
		["git", "rev-parse", "--verify", "FETCH_HEAD"],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=15,
	)
	if verify_fetch.returncode == 0:
		return "FETCH_HEAD"
	return origin_ref


def _read_remote_version(app_path: str, remote_ref: str, app_name: str) -> str:
	"""Read remote __version__ from <app>/__init__.py, nested path, or static pyproject.toml."""
	candidates = [
		"{0}:{1}/__init__.py".format(remote_ref, app_name),
		"{0}:{1}/{1}/__init__.py".format(remote_ref, app_name),
	]
	for spec in candidates:
		show_res = subprocess.run(
			["git", "show", spec],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=15,
		)
		if show_res.returncode == 0:
			ver = _extract_version_from_source(show_res.stdout)
			if ver:
				return ver

	pyproject_res = subprocess.run(
		["git", "show", "{0}:pyproject.toml".format(remote_ref)],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=15,
	)
	if pyproject_res.returncode == 0 and pyproject_res.stdout:
		match = re.search(r"""^version\s*=\s*['"]([^'"]+)['"]""", pyproject_res.stdout, re.MULTILINE)
		if match:
			return match.group(1).strip()
	return ""


def _check_app_updates(doc, bench_dir: str) -> Dict[str, object]:
	"""Fetch remote branch metadata for an installed app and persist update status fields."""
	app_name = (getattr(doc, "app_name", None) or "").strip()
	module_name = _resolve_module_name(app_name, getattr(doc, "repo_link", None), bench_dir)
	branch = (getattr(doc, "branch", None) or "").strip() or "main"
	if not MODULE_NAME_PATTERN.match(module_name):
		raise ValueError("Invalid app name: {0}".format(app_name))
	if ".." in branch or not BRANCH_PATTERN.match(branch):
		raise ValueError("Invalid branch name: {0}".format(branch))

	app_path = os.path.join(bench_dir, "apps", module_name)
	if not os.path.isdir(app_path):
		raise RuntimeError("App directory not found: {0}".format(app_path))

	prev_update_status = getattr(doc, "update_status", None) or "Unknown"
	prev_commit_summary = getattr(doc, "latest_commit_summary", None) or ""
	installed_ver = _read_installed_version(bench_dir, module_name)

	fetch_res = subprocess.run(
		["git", "fetch", "--no-tags", "origin", branch],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=90,
	)
	if fetch_res.returncode != 0:
		fetch_res = subprocess.run(
			["git", "fetch", "origin", branch],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=90,
		)
	if fetch_res.returncode != 0:
		err_msg = (fetch_res.stderr or fetch_res.stdout or "git fetch failed").strip()
		raise RuntimeError(err_msg)

	remote_ref = _resolve_remote_ref(app_path, branch)
	available_ver = _read_remote_version(app_path, remote_ref, module_name)

	rev_res = subprocess.run(
		["git", "rev-list", "--count", "HEAD..{0}".format(remote_ref)],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=15,
	)
	commits_behind = 0
	if rev_res.returncode == 0:
		count_str = (rev_res.stdout or "").strip()
		if count_str.isdigit():
			commits_behind = int(count_str)

	if commits_behind == 0:
		local_sha = subprocess.run(
			["git", "rev-parse", "HEAD"],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=15,
		)
		remote_sha = subprocess.run(
			["git", "rev-parse", remote_ref],
			cwd=app_path,
			capture_output=True,
			text=True,
			check=False,
			timeout=15,
		)
		l_hash = (local_sha.stdout or "").strip()
		r_hash = (remote_sha.stdout or "").strip()
		if local_sha.returncode == 0 and remote_sha.returncode == 0 and l_hash and r_hash and l_hash != r_hash:
			# Check whether HEAD already contains remote_ref (e.g. local ahead) before marking behind
			anc_res = subprocess.run(
				["git", "merge-base", "--is-ancestor", remote_ref, "HEAD"],
				cwd=app_path,
				capture_output=True,
				text=True,
				check=False,
				timeout=15,
			)
			if anc_res.returncode != 0:
				commits_behind = 1

	if not available_ver and commits_behind == 0 and installed_ver:
		available_ver = installed_ver

	log_res = subprocess.run(
		["git", "log", "-1", "--format=%h %s", remote_ref],
		cwd=app_path,
		capture_output=True,
		text=True,
		check=False,
		timeout=15,
	)
	latest_summary = (log_res.stdout or "").strip() if log_res.returncode == 0 else ""

	version_differs = bool(installed_ver and available_ver and installed_ver != available_ver)
	new_update_status = "Update Available" if (commits_behind > 0 or version_differs) else "Up to Date"
	if prev_update_status == "Updating":
		new_update_status = "Updating"

	checked_at = _now_timestamp()
	doc.db_set("installed_version", installed_ver)
	doc.db_set("available_version", available_ver)
	doc.db_set("commits_behind", commits_behind)
	doc.db_set("latest_commit_summary", latest_summary)
	doc.db_set("last_checked", checked_at)
	doc.db_set("update_status", new_update_status)

	return {
		"name": doc.name,
		"app_name": app_name,
		"installed_version": installed_ver,
		"available_version": available_ver,
		"commits_behind": commits_behind,
		"latest_commit_summary": latest_summary,
		"last_checked": checked_at,
		"update_status": new_update_status,
		"previous_update_status": prev_update_status,
		"previous_commit_summary": prev_commit_summary,
	}


def _get_installed_installer_names() -> List[str]:
	"""Return names of all App Installer records currently marked Installed."""
	if hasattr(frappe, "get_all"):
		return list(frappe.get_all("App Installer", filters={"status": "Installed"}, pluck="name") or [])
	return []


@frappe.whitelist(methods=["POST"])
def check_updates(name: Optional[str] = None) -> Dict[str, object]:
	"""Check upstream Git branch updates for one App Installer record or all Installed apps."""
	_require_app_installer_access("write")
	bench_dir = get_bench_path()

	if name:
		doc = frappe.get_doc("App Installer", name)
		doc.check_permission("write")
		try:
			result = _check_app_updates(doc, bench_dir)
		except Exception as exc:
			frappe.throw(_("Update check failed for {0}: {1}").format(doc.app_name, str(exc)))
		frappe.db.commit()
		return result

	checked: List[Dict[str, object]] = []
	updates_available: List[str] = []
	errors: List[Dict[str, str]] = []
	for doc_name in _get_installed_installer_names():
		try:
			doc = frappe.get_doc("App Installer", doc_name)
			doc.check_permission("write")
			res = _check_app_updates(doc, bench_dir)
			checked.append(res)
			if res["update_status"] == "Update Available":
				updates_available.append(res["app_name"])
		except Exception as exc:
			errors.append({"name": doc_name, "error": str(exc)})

	frappe.db.commit()
	return {
		"checked": checked,
		"updates_available": updates_available,
		"errors": errors,
	}


def _notify_system_managers_of_update(doc, update_info: Dict[str, object]) -> None:
	"""Create Notification Log alerts for System Manager users when a new app update is detected."""
	db_exists = getattr(getattr(frappe, "db", None), "exists", None)
	if not callable(db_exists) or not db_exists("DocType", "Notification Log"):
		return
	if not hasattr(frappe, "get_all"):
		return

	sm_users = frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "role": "System Manager"},
		pluck="parent",
	)
	if not sm_users:
		return

	enabled_users = frappe.get_all(
		"User",
		filters={"name": ["in", list(set(sm_users))], "enabled": 1},
		pluck="name",
	)
	app_name = update_info.get("app_name") or doc.app_name
	avail = update_info.get("available_version") or ""
	behind = update_info.get("commits_behind") or 0
	summary = update_info.get("latest_commit_summary") or ""
	detail = avail if avail else "{0} commit(s) behind".format(behind)
	subject = _("Update available for {0}: {1}").format(app_name, detail)

	for user in sorted(set(enabled_users or [])):
		if user == "Guest":
			continue
		notif = frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"from_user": "Administrator",
				"subject": subject,
				"type": "Alert",
				"document_type": "App Installer",
				"document_name": doc.name,
				"email_content": summary or subject,
			}
		)
		notif.insert(ignore_permissions=True)


def scheduled_check_updates() -> Dict[str, object]:
	"""Hourly scheduler job that checks Installed apps and alerts System Managers on new updates."""
	db_exists = getattr(getattr(frappe, "db", None), "exists", None)
	if callable(db_exists) and not db_exists("DocType", "App Installer"):
		return {"checked": 0, "notified": []}

	bench_dir = get_bench_path()
	checked_count = 0
	notified: List[str] = []

	for doc_name in _get_installed_installer_names():
		try:
			doc = frappe.get_doc("App Installer", doc_name)
			res = _check_app_updates(doc, bench_dir)
			checked_count += 1
			if res["update_status"] == "Update Available" and (
				res["previous_update_status"] != "Update Available"
				or (res["latest_commit_summary"] and res["latest_commit_summary"] != res["previous_commit_summary"])
			):
				_notify_system_managers_of_update(doc, res)
				notified.append(doc.app_name)
		except Exception:
			continue

	frappe.db.commit()
	return {"checked": checked_count, "notified": notified}


@frappe.whitelist(methods=["POST"])
def enqueue_update(name: str) -> Dict[str, object]:
	"""Queue a long background job to fast-forward update, migrate, build, and clear cache."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if hasattr(doc, "before_validate"):
		doc.before_validate()
	validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch, allow_legacy_app_name=True)
	_check_busy_state(doc)
	if doc.status != "Installed":
		frappe.throw(_("App {0} must be Installed before updating.").format(doc.app_name))

	doc.update_status = "Updating"
	doc.log = "Queued update...\n"
	doc.save()
	frappe.db.commit()

	frappe.enqueue(
		"app_installer.app_installer.doctype.app_installer.app_installer._run_update_job",
		queue="long",
		timeout=1800,
		app_doc_name=doc.name,
	)
	return {"name": doc.name, "status": doc.status, "update_status": doc.update_status}


@frappe.whitelist(methods=["POST"])
def enqueue_uninstall(name: str, remove_from_bench: int = 1) -> Dict[str, object]:
	"""Queue a long background job to permanently uninstall a non-core app from site/bench."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if is_protected_core_app(doc.app_name):
		frappe.throw(_("Cannot uninstall protected core app '{0}'.").format(doc.app_name))
	if not APP_NAME_PATTERN.match(doc.app_name or "") and not _LEGACY_APP_NAME_PATTERN.match(doc.app_name or ""):
		frappe.throw(_("Invalid App Name: {0}").format(doc.app_name))
	_check_busy_state(doc)
	if doc.status not in ("Installed", "Failed"):
		frappe.throw(_("App {0} cannot be uninstalled in state '{1}'.").format(doc.app_name, doc.status))

	doc.status = "Uninstalling"
	doc.log = "Queued uninstall...\n"
	doc.save()
	frappe.db.commit()

	frappe.enqueue(
		"app_installer.app_installer.doctype.app_installer.app_installer._run_uninstall_job",
		queue="long",
		timeout=1800,
		app_doc_name=doc.name,
		remove_from_bench=1 if int(remove_from_bench if remove_from_bench is not None else 1) else 0,
	)
	return {"name": doc.name, "status": doc.status}


def _read_required_apps(bench_dir: str, app_name: str) -> list[str]:
	"""Safely extract required_apps list from an app's hooks.py without importing it."""
	hooks_path = os.path.join(bench_dir, "apps", app_name, app_name, "hooks.py")
	if not os.path.isfile(hooks_path):
		return []
	try:
		with open(hooks_path, encoding="utf-8") as fh:
			tree = ast.parse(fh.read(), filename=hooks_path)
		for node in tree.body:
			if isinstance(node, ast.Assign):
				for target in node.targets:
					if isinstance(target, ast.Name) and target.id == "required_apps":
						val = ast.literal_eval(node.value)
						if isinstance(val, (list, tuple)):
							deps = []
							for item in val:
								if not isinstance(item, str):
									continue
								raw = item.strip().split("/")[-1]
								if MODULE_NAME_PATTERN.match(raw):
									deps.append(raw)
							return deps
	except Exception:
		return []
	return []


def _get_frappe_major_branch() -> str | None:
	"""Return the matching version branch (e.g. 'version-16') from frappe.__version__."""
	version = getattr(frappe, "__version__", "") or ""
	major = str(version).split(".", 1)[0].strip()
	if major.isdigit():
		return f"version-{major}"
	return None


def _get_dependency_branch(req_app: str, bench_dir: str) -> str | None:
	"""Pick a compatible tag/branch for official dependencies (e.g. match hrms to erpnext version)."""
	if req_app == "hrms":
		try:
			import erpnext

			erp_ver = str(getattr(erpnext, "__version__", "") or "")
			parts = erp_ver.split(".")
			if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
				prefix = f"v{parts[0]}.{parts[1]}."
				res = subprocess.run(
					["git", "ls-remote", "--tags", "https://github.com/frappe/hrms.git", f"{prefix}*"],
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
					timeout=15,
				)
				if res.returncode == 0 and res.stdout:
					tags: list[tuple[int, str]] = []
					for line in res.stdout.splitlines():
						ref = line.split("\t")[-1].strip()
						if not ref.startswith("refs/tags/") or ref.endswith("^{}"):
							continue
						tag = _strip_prefix(ref, "refs/tags/")
						patch_str = _strip_prefix(tag, prefix)
						if patch_str.isdigit():
							tags.append((int(patch_str), tag))
					if tags:
						tags.sort(reverse=True)
						return tags[0][1]
		except Exception:
			pass
	return _get_frappe_major_branch()


def _ensure_app_in_apps_txt(bench_dir: str, app_name: str) -> bool:
	"""Ensure app_name is registered cleanly on its own line in sites/apps.txt."""
	apps_txt_path = os.path.join(bench_dir, "sites", "apps.txt")
	os.makedirs(os.path.dirname(apps_txt_path), exist_ok=True)
	existing: list[str] = []
	if os.path.isfile(apps_txt_path):
		with open(apps_txt_path, encoding="utf-8") as fh:
			existing = [line.strip() for line in fh.read().splitlines() if line.strip()]
	if app_name in existing:
		return False
	existing.append(app_name)
	with open(apps_txt_path, "w", encoding="utf-8") as fh:
		fh.write("\n".join(existing) + "\n")
	return True


def _resolve_bench_executable(bench_dir: str) -> str:
	"""Locate the bench CLI executable on PATH or inside the bench virtualenv."""
	which_bench = shutil.which("bench")
	if which_bench:
		return which_bench
	env_bench = os.path.join(bench_dir, "env", "bin", "bench")
	if os.path.isfile(env_bench):
		return env_bench
	return "bench"


def _format_step_output(title: str, cmd_list: list[str], result: subprocess.CompletedProcess) -> str:
	"""Format command invocation and captured stdout/stderr for the Shell log."""
	lines = [f"=== {title} ===", f"$ {' '.join(cmd_list)}"]
	if result.stdout:
		lines.append(result.stdout.rstrip())
	if result.stderr:
		lines.append(result.stderr.rstrip())
	lines.append(f"[exit code: {result.returncode}]")
	return "\n".join(lines)


def _run_install_job(app_doc_name: str) -> None:
	"""Background worker that backs up the site and installs a standalone Frappe app via bench."""
	doc = frappe.get_doc("App Installer", app_doc_name)
	log_sections: list[str] = []

	try:
		validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch)

		bench_dir = get_bench_path()
		site = getattr(frappe.local, "site", None)
		if not site:
			raise RuntimeError("Current Frappe site could not be determined.")

		bench_cmd = _resolve_bench_executable(bench_dir)
		module_name = _resolve_module_name(doc.app_name, doc.repo_link, bench_dir)
		if not MODULE_NAME_PATTERN.match(module_name or ""):
			raise ValueError("Could not derive valid module name from: {0}".format(doc.app_name))
		app_path = os.path.join(bench_dir, "apps", module_name)
		installed_apps = set(frappe.get_installed_apps() or [])
		apps_root = os.path.join(bench_dir, "apps")
		try:
			before_apps = set(os.listdir(apps_root)) if os.path.isdir(apps_root) else set()
		except OSError:
			before_apps = set()

		pre_install_steps = [
			("Site Backup", [bench_cmd, "--site", site, "backup"], False),
			(
				"Download Repository",
				[bench_cmd, "get-app", "--branch", doc.branch, "--skip-assets", doc.repo_link],
				os.path.isdir(app_path),
			),
		]

		added_apps_txt: list[str] = []

		def rollback_apps_txt() -> None:
			for added_app in added_apps_txt:
				try:
					_remove_app_from_apps_txt(bench_dir, added_app)
				except Exception:
					pass

		def run_step(title: str, cmd_list: list[str], should_skip: bool) -> bool:
			if should_skip:
				log_sections.append(f"=== {title} ===\nSkipped (already present).")
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()
				return True

			result = subprocess.run(
				cmd_list,
				cwd=bench_dir,
				capture_output=True,
				text=True,
				check=False,
			)
			stderr_lower = (result.stderr or "").lower()
			unsupported_flags = [
				flag for flag in ("--skip-assets", "--force")
				if flag in cmd_list and flag in (result.stderr or "")
			]
			if result.returncode != 0 and unsupported_flags and "no such option" in stderr_lower:
				cmd_list = [arg for arg in cmd_list if arg not in unsupported_flags]
				result = subprocess.run(
					cmd_list,
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
				)
			log_sections.append(_format_step_output(title, cmd_list, result))
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()

			if result.returncode != 0:
				rollback_apps_txt()
				doc.db_set("status", "Failed")
				frappe.db.commit()
				return False
			return True

		for title, cmd_list, should_skip in pre_install_steps:
			if not run_step(title, cmd_list, should_skip):
				return

		if not os.path.isdir(app_path) and os.path.isdir(apps_root):
			try:
				after_apps = set(os.listdir(apps_root))
			except OSError:
				after_apps = set()
			new_dirs = [d for d in (after_apps - before_apps) if MODULE_NAME_PATTERN.match(d) and os.path.isdir(os.path.join(apps_root, d))]
			if len(new_dirs) == 1:
				module_name = new_dirs[0]
				app_path = os.path.join(apps_root, module_name)

		post_download_steps = [
			(
				"Install App on Site",
				[bench_cmd, "--site", site, "install-app", module_name, "--force"],
				module_name in installed_apps,
			),
			("Run Site Migrate", [bench_cmd, "--site", site, "migrate"], False),
			("Build App Assets", [bench_cmd, "build", "--app", module_name], False),
			("Clear Site Cache", [bench_cmd, "--site", site, "clear-cache"], False),
		]

		deps_to_install: list[str] = []
		deps_to_build: list[str] = []
		seen_deps: set[str] = {module_name}
		pending_deps = list(_read_required_apps(bench_dir, module_name))
		while pending_deps:
			req_app = pending_deps.pop(0)
			if req_app in seen_deps:
				continue
			seen_deps.add(req_app)

			req_path = os.path.join(bench_dir, "apps", req_app)
			if not os.path.isdir(req_path):
				dep_branch = _get_dependency_branch(req_app, bench_dir)
				dep_cmd = [bench_cmd, "get-app"]
				if dep_branch:
					dep_cmd.extend(["--branch", dep_branch])
				dep_cmd.extend(["--skip-assets", req_app])
				if not run_step(f"Download Dependency ({req_app})", dep_cmd, False):
					return
			if req_app not in installed_apps:
				deps_to_install.append(req_app)
				deps_to_build.append(req_app)
			if _ensure_app_in_apps_txt(bench_dir, req_app):
				added_apps_txt.append(req_app)
				log_sections.append(f"=== Register Dependency ({req_app}) ===\nAdded '{req_app}' to sites/apps.txt.")
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()

			for nested_dep in _read_required_apps(bench_dir, req_app):
				if nested_dep not in seen_deps:
					pending_deps.append(nested_dep)

		if _ensure_app_in_apps_txt(bench_dir, module_name):
			added_apps_txt.append(module_name)
			log_sections.append(f"=== Register App ===\nAdded '{module_name}' to sites/apps.txt.")
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()

		# Install missing dependencies deepest-first so required_apps install cleanly with --force recovery
		for dep_app in reversed(deps_to_install):
			post_download_steps.insert(
				0,
				(
					f"Install Dependency ({dep_app})",
					[bench_cmd, "--site", site, "install-app", dep_app, "--force"],
					False,
				),
			)

		for dep_app in deps_to_build:
			post_download_steps.insert(
				-1,
				(f"Build Dependency Assets ({dep_app})", [bench_cmd, "build", "--app", dep_app], False),
			)

		# Touch dev web reloader right after pip/get-app and BEFORE install-app writes installed_apps,
		# so web.1 reloads sys.path before Desk polls encounter the newly installed module.
		_touch_dev_web_reloader(bench_dir)

		for title, cmd_list, should_skip in post_download_steps:
			if not run_step(title, cmd_list, should_skip):
				return

		access_summary = _apply_app_access(module_name, getattr(doc, "grant_roles", None))
		if access_summary["roles"] or access_summary["modules"]:
			log_sections.append(
				"=== Configure App Access ===\n"
				f"Roles: {', '.join(access_summary['roles']) or 'None'}\n"
				f"Modules: {', '.join(access_summary['modules']) or 'None'}\n"
				f"Users unblocked: {access_summary['unblocked_users']}, "
				f"Workspaces updated: {access_summary['updated_workspaces']}, "
				f"Desktop Icons updated: {access_summary['updated_icons']}"
			)
			doc.db_set("log", "\n\n".join(log_sections))

		doc.db_set("status", "Installed")
		installed_ver = _read_installed_version(bench_dir, module_name)
		doc.db_set("installed_version", installed_ver)
		doc.db_set("available_version", installed_ver)
		doc.db_set("commits_behind", 0)
		doc.db_set("update_status", "Up to Date")
		doc.db_set("last_checked", _now_timestamp())
		frappe.db.commit()
		_reload_web_server(bench_dir, bench_cmd)

	except Exception as exc:
		if "rollback_apps_txt" in locals():
			rollback_apps_txt()
		log_sections.append("=== Error ===\n{0}".format(exc))
		doc.db_set("log", "\n\n".join(log_sections))
		doc.db_set("status", "Failed")
		frappe.db.commit()


def _touch_dev_web_reloader(bench_dir: str) -> None:
	"""Touch apps/frappe/frappe/app.py so Werkzeug reloads web.1 in dev mode (bench start)."""
	try:
		app_py = os.path.join(bench_dir, "apps", "frappe", "frappe", "app.py")
		if os.path.isfile(app_py):
			os.utime(app_py, None)
	except Exception:
		pass


def _reload_web_server(bench_dir: str, bench_cmd: str) -> None:
	"""Reload web workers via bench restart (production) and touch app.py for dev reloader."""
	try:
		subprocess.run(
			[bench_cmd, "restart"],
			cwd=bench_dir,
			capture_output=True,
			text=True,
			check=False,
			timeout=30,
		)
	except Exception:
		pass

	# In dev mode (`bench start`), `bench restart` may return 0 as a no-op without restarting `web.1`.
	_touch_dev_web_reloader(bench_dir)


def _execute_logged_step(
	doc,
	log_sections: List[str],
	title: str,
	cmd_list: List[str],
	cwd: str,
	fail_field: str = "status",
	fail_value: str = "Failed",
	input_text: Optional[str] = None,
) -> bool:
	"""Run a subprocess command without shell, stream output to doc.log, and mark failure state."""
	run_kwargs = {
		"cwd": cwd,
		"capture_output": True,
		"text": True,
		"check": False,
	}
	if input_text is not None:
		run_kwargs["input"] = input_text
	result = subprocess.run(cmd_list, **run_kwargs)
	log_sections.append(_format_step_output(title, cmd_list, result))
	doc.db_set("log", "\n\n".join(log_sections))
	frappe.db.commit()
	if result.returncode != 0:
		doc.db_set(fail_field, fail_value)
		frappe.db.commit()
		return False
	return True


def _run_update_job(app_doc_name: str) -> None:
	"""Background worker that backs up the site, pulls fast-forward updates, migrates, and builds."""
	doc = frappe.get_doc("App Installer", app_doc_name)
	log_sections: List[str] = []

	try:
		validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch, allow_legacy_app_name=True)

		bench_dir = get_bench_path()
		site = getattr(frappe.local, "site", None)
		if not site:
			raise RuntimeError("Current Frappe site could not be determined.")

		bench_cmd = _resolve_bench_executable(bench_dir)
		module_name = _resolve_module_name(doc.app_name, getattr(doc, "repo_link", None), bench_dir)
		app_path = os.path.join(bench_dir, "apps", module_name)
		if not os.path.isdir(app_path):
			raise RuntimeError("App directory does not exist: {0}".format(app_path))

		steps = [
			("Site Backup", [bench_cmd, "--site", site, "backup"], bench_dir),
			("Fetch Updates", ["git", "fetch", "origin", doc.branch], app_path),
			("Pull Fast-Forward", ["git", "pull", "--ff-only", "origin", doc.branch], app_path),
			("Run Site Migrate", [bench_cmd, "--site", site, "migrate"], bench_dir),
			("Build App Assets", [bench_cmd, "build", "--app", module_name], bench_dir),
			("Clear Site Cache", [bench_cmd, "--site", site, "clear-cache"], bench_dir),
		]

		for title, cmd_list, step_cwd in steps:
			if not _execute_logged_step(
				doc,
				log_sections,
				title,
				cmd_list,
				step_cwd,
				fail_field="update_status",
				fail_value="Unknown",
			):
				return

		installed_ver = _read_installed_version(bench_dir, module_name)
		doc.db_set("installed_version", installed_ver)
		doc.db_set("available_version", installed_ver)
		doc.db_set("commits_behind", 0)
		doc.db_set("update_status", "Up to Date")
		doc.db_set("last_checked", _now_timestamp())
		frappe.db.commit()
		_reload_web_server(bench_dir, bench_cmd)

	except Exception as exc:
		log_sections.append("=== Error ===\n{0}".format(exc))
		doc.db_set("log", "\n\n".join(log_sections))
		doc.db_set("update_status", "Unknown")
		frappe.db.commit()


def _remove_app_from_apps_txt(bench_dir: str, app_name: str) -> bool:
	"""Remove app_name from sites/apps.txt if present."""
	apps_txt_path = os.path.join(bench_dir, "sites", "apps.txt")
	if not os.path.isfile(apps_txt_path):
		return False
	with open(apps_txt_path, encoding="utf-8") as fh:
		existing = [line.strip() for line in fh.read().splitlines() if line.strip()]
	if app_name not in existing:
		return False
	updated = [item for item in existing if item != app_name]
	with open(apps_txt_path, "w", encoding="utf-8") as fh:
		fh.write("\n".join(updated) + ("\n" if updated else ""))
	return True


def _force_remove_readonly(func, path, exc_info):
	"""Clear read-only attributes (e.g. .git pack files) during shutil.rmtree."""
	try:
		os.chmod(path, 0o700)
		func(path)
	except Exception:
		pass


def _cleanup_app_bench_files(bench_dir: str, app_name: str) -> List[str]:
	"""Ensure pip package, apps.txt entry, and apps/<app_name> folder are removed."""
	notes: List[str] = []
	if _remove_app_from_apps_txt(bench_dir, app_name):
		notes.append("Removed '{0}' from sites/apps.txt.".format(app_name))

	pip_bin = os.path.join(bench_dir, "env", "bin", "pip")
	if os.path.isfile(pip_bin):
		pip_res = subprocess.run(
			[pip_bin, "uninstall", "-y", app_name],
			cwd=bench_dir,
			capture_output=True,
			text=True,
			check=False,
		)
		if pip_res.returncode == 0:
			notes.append("Uninstalled Python package '{0}'.".format(app_name))

	app_path = os.path.join(bench_dir, "apps", app_name)
	if os.path.isdir(app_path):
		shutil.rmtree(app_path, onerror=_force_remove_readonly)
		if not os.path.isdir(app_path):
			notes.append("Deleted folder '{0}'.".format(app_path))
	return notes


def _cleanup_app_site_records(app_name: str, doc_name: str) -> None:
	"""Clean up leftover site DocType/workspace/module/notification records for an uninstalled app."""
	if not hasattr(frappe, "db") or not hasattr(frappe.db, "exists") or not hasattr(frappe.db, "delete"):
		return

	modules: List[str] = []
	if hasattr(frappe, "get_all") and frappe.db.exists("DocType", "Module Def"):
		try:
			modules = list(frappe.get_all("Module Def", filters={"app_name": app_name}, pluck="name") or [])
		except Exception:
			modules = []

	if modules:
		for dt, field in (
			("Block Module", "module"),
			("Workspace", "module"),
			("Workspace Sidebar", "module"),
			("Sidebar", "module"),
		):
			if frappe.db.exists("DocType", dt):
				try:
					frappe.db.delete(dt, {field: ["in", modules]})
				except Exception:
					pass

	for dt, field in (
		("Desktop Icon", "app"),
		("Workspace", "app"),
		("Workspace Sidebar", "app"),
		("Sidebar", "app"),
		("Module Def", "app_name"),
		("Installed Application", "app_name"),
	):
		if frappe.db.exists("DocType", dt):
			try:
				frappe.db.delete(dt, {field: app_name})
			except Exception:
				pass

	if frappe.db.exists("DocType", "Notification Log"):
		try:
			frappe.db.delete(
				"Notification Log",
				{"document_type": "App Installer", "document_name": doc_name},
			)
		except Exception:
			pass


def _run_uninstall_job(app_doc_name: str, remove_from_bench: int = 1) -> None:
	"""Background worker that backs up, uninstalls from site, cleans bench/site artifacts, and deletes record."""
	doc = frappe.get_doc("App Installer", app_doc_name)
	log_sections: List[str] = []

	try:
		if is_protected_core_app(doc.app_name):
			raise RuntimeError("Cannot uninstall protected core app '{0}'.".format(doc.app_name))

		bench_dir = get_bench_path()
		module_name = _resolve_module_name(doc.app_name, getattr(doc, "repo_link", None), bench_dir)
		if not MODULE_NAME_PATTERN.match(module_name or ""):
			raise ValueError("Invalid App Name: {0}".format(doc.app_name))

		site = getattr(frappe.local, "site", None)
		if not site:
			raise RuntimeError("Current Frappe site could not be determined.")

		bench_cmd = _resolve_bench_executable(bench_dir)
		installed_apps = set(frappe.get_installed_apps() or [])
		app_path = os.path.join(bench_dir, "apps", module_name)

		if not _execute_logged_step(
			doc, log_sections, "Site Backup", [bench_cmd, "--site", site, "backup"], bench_dir
		):
			return

		if module_name in installed_apps:
			uninstall_cmd = [bench_cmd, "--site", site, "uninstall-app", module_name, "--yes"]
			uninstall_res = subprocess.run(
				uninstall_cmd,
				cwd=bench_dir,
				capture_output=True,
				text=True,
				check=False,
			)
			if uninstall_res.returncode != 0:
				force_cmd = uninstall_cmd + ["--force"]
				force_res = subprocess.run(
					force_cmd,
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
				)
				if force_res.returncode == 0 or "--force" not in (force_res.stderr or ""):
					uninstall_cmd = force_cmd
					uninstall_res = force_res

			log_sections.append(_format_step_output("Uninstall App from Site", uninstall_cmd, uninstall_res))
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()
			if uninstall_res.returncode != 0:
				_cleanup_app_site_records(module_name, doc.name)
				log_sections.append(
					"=== Fallback Site Cleanup ===\nCleaned remaining site metadata for '{0}'.".format(module_name)
				)
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()
		else:
			log_sections.append("=== Uninstall App from Site ===\nSkipped (not installed on site).")
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()

		_cleanup_app_site_records(module_name, doc.name)

		if int(remove_from_bench if remove_from_bench is not None else 1):
			if os.path.isdir(app_path):
				rm_cmd = [bench_cmd, "remove-app", module_name]
				rm_res = subprocess.run(
					rm_cmd,
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
					input="y\n",
				)
				log_sections.append(_format_step_output("Remove App from Bench", rm_cmd, rm_res))
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()
			else:
				log_sections.append("=== Remove App from Bench ===\nSkipped (app directory not present).")
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()

			bench_cleanup_notes = _cleanup_app_bench_files(bench_dir, module_name)
			if bench_cleanup_notes:
				log_sections.append("=== Bench Files Cleanup ===\n" + "\n".join(bench_cleanup_notes))
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()

		clear_res = subprocess.run(
			[bench_cmd, "--site", site, "clear-cache"],
			cwd=bench_dir,
			capture_output=True,
			text=True,
			check=False,
		)
		log_sections.append(_format_step_output("Clear Site Cache", [bench_cmd, "--site", site, "clear-cache"], clear_res))
		doc.db_set("log", "\n\n".join(log_sections))
		if hasattr(frappe, "clear_cache"):
			frappe.clear_cache()

		if hasattr(frappe, "delete_doc"):
			try:
				frappe.delete_doc("App Installer", doc.name, ignore_permissions=True, force=True)
			except TypeError:
				frappe.delete_doc("App Installer", doc.name, ignore_permissions=True)
		frappe.db.commit()
		_reload_web_server(bench_dir, bench_cmd)

	except Exception as exc:
		log_sections.append("=== Error ===\n{0}".format(exc))
		doc.db_set("log", "\n\n".join(log_sections))
		doc.db_set("status", "Failed")
		frappe.db.commit()
