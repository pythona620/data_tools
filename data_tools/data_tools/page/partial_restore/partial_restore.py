# -*- coding: utf-8 -*-
# Copyright (c) 2025, Admin and contributors
# For license information, please see license.txt

import frappe
import json
import os
import zipfile
from frappe import _
from io import BytesIO
import base64
import uuid
import logging
from frappe.utils.background_jobs import enqueue
from data_tools.data_tools.doctype_dependencies import (
	topological_sort,
	validate_restore_order
)

logger = logging.getLogger(__name__)

# Site component keys supported by this restore module
_SITE_COMPONENTS = ['site_config', 'private_files', 'public_files']

_SITE_COMP_META = {
	'site_config':   {'label': 'Site Config',   'path_prefix': 'site_config/'},
	'private_files': {'label': 'Private Files', 'path_prefix': 'private_files/'},
	'public_files':  {'label': 'Public Files',  'path_prefix': 'public_files/'},
}


def safe_log_error(message, title="Restore Error"):
	"""Log error safely, truncating to avoid CharacterLengthExceededError."""
	try:
		truncated = str(message)[:140]
		frappe.log_error(truncated, title)
	except Exception:
		logger.error(f"[{title}] {message}")


@frappe.whitelist()
def parse_backup_file(file_data, filename):
	"""Parse uploaded backup file and return metadata including site components."""
	try:
		file_bytes = base64.b64decode(file_data.split(',')[1] if ',' in file_data else file_data)

		if filename.endswith('.sql'):
			return parse_sql_file(file_bytes, filename)
		else:
			return parse_zip_backup(file_bytes, filename)

	except Exception as e:
		safe_log_error(f"Error parsing backup file: {str(e)}")
		return {"success": False, "error": str(e)}


def parse_zip_backup(file_bytes, filename):
	"""Parse ZIP backup — handles both JSON+site-components and SQL+site-components."""
	zip_buffer = BytesIO(file_bytes)
	with zipfile.ZipFile(zip_buffer, 'r') as zf:
		names = zf.namelist()

	# Detect what's in the zip
	has_backup_json = 'backup_data.json' in names
	has_metadata_json = 'metadata.json' in names

	# Detect SQL file inside zip (when SQL format was wrapped for site components)
	sql_entry = next((n for n in names if n.endswith('.sql') and '/' not in n), None)

	# Detect site components present
	site_components_found = []
	for comp_key, meta in _SITE_COMP_META.items():
		prefix = meta['path_prefix']
		# component present if at least one entry starts with its prefix
		if any(n.startswith(prefix) for n in names):
			site_components_found.append(comp_key)
	# Also detect site_config as a single file
	if 'site_config/site_config.json' in names and 'site_config' not in site_components_found:
		site_components_found.append('site_config')

	# Count files per component
	site_component_info = []
	for comp_key in site_components_found:
		prefix = _SITE_COMP_META[comp_key]['path_prefix']
		label = _SITE_COMP_META[comp_key]['label']
		count = len([n for n in names if n.startswith(prefix) and not n.endswith('/')])
		site_component_info.append({
			'key': comp_key,
			'label': label,
			'file_count': count
		})

	# Parse doctype data
	if has_backup_json and has_metadata_json:
		result = _parse_json_doctype_zip(file_bytes)
	elif sql_entry:
		result = _parse_sql_from_zip(file_bytes, sql_entry)
	else:
		result = {
			"success": True,
			"file_type": "zip",
			"backup_info": {"created_by": "Unknown", "creation_date": "Unknown",
							"frappe_version": "Unknown", "total_doctypes": 0, "total_records": 0},
			"doctypes": [],
			"metadata": {}
		}

	result['site_components'] = site_component_info
	return result


def _parse_json_doctype_zip(file_bytes):
	"""Parse a zip that contains backup_data.json + metadata.json."""
	zip_buffer = BytesIO(file_bytes)
	with zipfile.ZipFile(zip_buffer, 'r') as zf:
		metadata = json.loads(zf.read('metadata.json').decode('utf-8'))
		backup_data = json.loads(zf.read('backup_data.json').decode('utf-8'))

	return {
		"success": True,
		"file_type": "json",
		"metadata": metadata,
		"backup_info": backup_data.get("backup_info", {}),
		"doctypes": [
			{"doctype": dt["doctype"], "record_count": dt["record_count"]}
			for dt in backup_data.get("doctypes", [])
		]
	}


def _parse_sql_from_zip(file_bytes, sql_entry):
	"""Parse a zip that contains a .sql file (SQL format wrapped in zip)."""
	zip_buffer = BytesIO(file_bytes)
	with zipfile.ZipFile(zip_buffer, 'r') as zf:
		sql_bytes = zf.read(sql_entry)
	result = parse_sql_file(sql_bytes, sql_entry)
	result['file_type'] = 'sql_zip'  # SQL inside zip
	result['sql_entry'] = sql_entry
	return result


def parse_sql_file(file_bytes, filename):
	"""Parse SQL backup file and extract metadata."""
	sql_content = file_bytes.decode('utf-8')

	doctypes = []
	total_records = 0
	created_by = "Unknown"
	creation_date = "Unknown"
	frappe_version = "Unknown"

	lines = sql_content.split('\n')
	current_doctype = None
	for line in lines:
		line = line.strip()
		if line.startswith('-- Created by:'):
			created_by = line.split(':', 1)[1].strip()
		elif line.startswith('-- Creation date:'):
			creation_date = line.split(':', 1)[1].strip()
		elif line.startswith('-- Frappe version:'):
			frappe_version = line.split(':', 1)[1].strip()
		elif line.startswith('-- DocType:'):
			current_doctype = line.split(':', 1)[1].strip()
		elif line.startswith('-- Records exported:') and current_doctype:
			try:
				record_count = int(line.split(':')[1].strip())
			except Exception:
				record_count = 0
			doctypes.append({"doctype": current_doctype, "record_count": record_count})
			total_records += record_count
			current_doctype = None

	return {
		"success": True,
		"file_type": "sql",
		"site_components": [],  # pure .sql has no site components
		"metadata": {
			"doctypes": [dt["doctype"] for dt in doctypes],
			"total_records": total_records,
			"created_by": created_by,
			"creation_date": creation_date
		},
		"backup_info": {
			"created_by": created_by,
			"creation_date": creation_date,
			"frappe_version": frappe_version,
			"total_doctypes": len(doctypes),
			"total_records": total_records
		},
		"doctypes": doctypes
	}


@frappe.whitelist()
def start_restore_job(file_data, filename, selected_doctypes=None, selected_site_components=None):
	"""Start a background job for restore operation."""
	if selected_doctypes and isinstance(selected_doctypes, str):
		selected_doctypes = json.loads(selected_doctypes)
	if selected_site_components and isinstance(selected_site_components, str):
		selected_site_components = json.loads(selected_site_components)

	# Validate site components
	selected_site_components = [c for c in (selected_site_components or []) if c in _SITE_COMPONENTS]

	job_id = str(uuid.uuid4())
	cache_key = f"restore_job_{job_id}"

	frappe.cache().set_value(
		cache_key,
		{
			'file_data': file_data,
			'filename': filename,
			'selected_doctypes': selected_doctypes,
			'selected_site_components': selected_site_components,
			'status': 'queued',
			'progress': 'Restore job queued...'
		},
		expires_in_sec=50400
	)

	enqueue(
		execute_restore_job,
		queue='long',
		timeout=43200,
		job_id=job_id,
		restore_job_id=job_id,
		file_data=file_data,
		filename=filename,
		selected_doctypes=selected_doctypes,
		selected_site_components=selected_site_components
	)

	return {'success': True, 'job_id': job_id, 'message': 'Restore job started'}


def execute_restore_job(restore_job_id, file_data, filename,
						selected_doctypes=None, selected_site_components=None):
	"""Execute restore operation in background."""
	try:
		update_job_progress(restore_job_id, 'Processing restore...')

		result = restore_backup_sync(
			file_data, filename, selected_doctypes,
			selected_site_components, restore_job_id
		)

		cache_key = f"restore_job_{restore_job_id}"
		frappe.cache().set_value(
			cache_key,
			{
				'status': 'completed' if result.get('success') else 'failed',
				'progress': 'Restore completed',
				'result': result
			},
			expires_in_sec=50400
		)

	except Exception as e:
		safe_log_error(f"Error in restore job {restore_job_id}: {str(e)}")
		cache_key = f"restore_job_{restore_job_id}"
		frappe.cache().set_value(
			cache_key,
			{'status': 'failed', 'progress': 'Restore failed', 'error': str(e)},
			expires_in_sec=50400
		)


def update_job_progress(job_id, message):
	"""Update restore job progress in cache."""
	cache_key = f"restore_job_{job_id}"
	job_data = frappe.cache().get_value(cache_key) or {}
	job_data['progress'] = message
	job_data['status'] = 'running'
	frappe.cache().set_value(cache_key, job_data, expires_in_sec=50400)


@frappe.whitelist()
def get_restore_job_status(job_id):
	"""Get status of restore job."""
	cache_key = f"restore_job_{job_id}"
	job_data = frappe.cache().get_value(cache_key)
	if not job_data:
		return {'status': 'not_found', 'message': 'Job not found'}
	return job_data


@frappe.whitelist()
def restore_backup(file_data, filename, selected_doctypes=None, selected_site_components=None):
	"""Restore data from backup file (wrapper)."""
	if selected_doctypes and isinstance(selected_doctypes, str):
		selected_doctypes = json.loads(selected_doctypes)
	if selected_site_components and isinstance(selected_site_components, str):
		selected_site_components = json.loads(selected_site_components)
	return start_restore_job(file_data, filename, selected_doctypes, selected_site_components)


def restore_backup_sync(file_data, filename, selected_doctypes=None,
						selected_site_components=None, job_id=None):
	"""Restore data from backup file (synchronous — used by background job)."""
	try:
		if selected_doctypes and isinstance(selected_doctypes, str):
			selected_doctypes = json.loads(selected_doctypes)
		if selected_site_components and isinstance(selected_site_components, str):
			selected_site_components = json.loads(selected_site_components)

		file_bytes = base64.b64decode(file_data.split(',')[1] if ',' in file_data else file_data)

		restore_log = []
		summary = {"total_doctypes": 0, "success": 0, "errors": 0}

		# ── Doctype restore ───────────────────────────────────────────────
		if filename.endswith('.sql'):
			# Pure SQL file — restore doctypes from SQL
			if selected_doctypes or not selected_site_components:
				dt_result = restore_sql_backup(file_bytes, filename, selected_doctypes, job_id)
				restore_log.extend(dt_result.get('restore_log', []))
				summary['total_doctypes'] += dt_result.get('summary', {}).get('total_doctypes', 0)
				summary['success'] += dt_result.get('summary', {}).get('success', 0)
				summary['errors'] += dt_result.get('summary', {}).get('errors', 0)
		else:
			# ZIP file — may contain JSON doctypes or SQL-in-zip, plus site components
			zip_buffer = BytesIO(file_bytes)
			with zipfile.ZipFile(zip_buffer, 'r') as zf:
				names = zf.namelist()

			has_backup_json = 'backup_data.json' in names
			sql_entry = next((n for n in names if n.endswith('.sql') and '/' not in n), None)

			if has_backup_json and (selected_doctypes is None or len(selected_doctypes or []) > 0):
				if job_id:
					update_job_progress(job_id, 'Restoring doctypes from JSON backup...')
				dt_result = restore_json_backup(file_bytes, filename, selected_doctypes, job_id)
				restore_log.extend(dt_result.get('restore_log', []))
				summary['total_doctypes'] += dt_result.get('summary', {}).get('total_doctypes', 0)
				summary['success'] += dt_result.get('summary', {}).get('success', 0)
				summary['errors'] += dt_result.get('summary', {}).get('errors', 0)
			elif sql_entry and (selected_doctypes is None or len(selected_doctypes or []) > 0):
				if job_id:
					update_job_progress(job_id, f'Restoring doctypes from SQL ({sql_entry})...')
				# Extract the SQL from the zip and restore it
				zip_buffer2 = BytesIO(file_bytes)
				with zipfile.ZipFile(zip_buffer2, 'r') as zf:
					sql_bytes = zf.read(sql_entry)
				dt_result = restore_sql_backup(sql_bytes, sql_entry, selected_doctypes, job_id)
				restore_log.extend(dt_result.get('restore_log', []))
				summary['total_doctypes'] += dt_result.get('summary', {}).get('total_doctypes', 0)
				summary['success'] += dt_result.get('summary', {}).get('success', 0)
				summary['errors'] += dt_result.get('summary', {}).get('errors', 0)

		# ── Site components restore ───────────────────────────────────────
		if selected_site_components:
			if job_id:
				update_job_progress(job_id, 'Restoring site components...')
			sc_result = restore_site_components(file_bytes, selected_site_components, job_id)
			restore_log.extend(sc_result.get('restore_log', []))
			summary['success'] += sc_result.get('summary', {}).get('success', 0)
			summary['errors'] += sc_result.get('summary', {}).get('errors', 0)

		return {"success": True, "restore_log": restore_log, "summary": summary}

	except Exception as e:
		safe_log_error(f"Error in restore_backup_sync: {str(e)}")
		return {"success": False, "error": str(e)}


def restore_site_components(file_bytes, site_components, job_id=None):
	"""Extract and restore site components (site_config, private_files, public_files) from the zip."""
	restore_log = []
	success_count = 0
	error_count = 0

	try:
		zip_buffer = BytesIO(file_bytes)
		with zipfile.ZipFile(zip_buffer, 'r') as zf:
			names = zf.namelist()

			# ── site_config ──────────────────────────────────────────────
			if 'site_config' in site_components:
				if job_id:
					update_job_progress(job_id, 'Restoring site_config...')
				try:
					cfg_arc = 'site_config/site_config.json'
					if cfg_arc in names:
						cfg_bytes = zf.read(cfg_arc)
						cfg_path = frappe.get_site_path('site_config.json')
						# Backup existing config first
						backup_cfg = cfg_path + '.bak'
						if os.path.exists(cfg_path):
							import shutil
							shutil.copy2(cfg_path, backup_cfg)
						with open(cfg_path, 'wb') as f:
							f.write(cfg_bytes)
						restore_log.append({
							"doctype": "Site Config",
							"status": "success",
							"message": f"site_config.json restored (original backed up to site_config.json.bak)"
						})
						success_count += 1
					else:
						restore_log.append({
							"doctype": "Site Config",
							"status": "warning",
							"message": "site_config/site_config.json not found in zip"
						})
				except Exception as e:
					restore_log.append({
						"doctype": "Site Config",
						"status": "error",
						"message": str(e)
					})
					error_count += 1
					safe_log_error(f"Restore site_config failed: {e}", "Site Restore")

			# ── private_files ────────────────────────────────────────────
			if 'private_files' in site_components:
				if job_id:
					update_job_progress(job_id, 'Restoring private files...')
				try:
					dest_dir = frappe.get_site_path('private', 'files')
					os.makedirs(dest_dir, exist_ok=True)
					entries = [n for n in names if n.startswith('private_files/') and not n.endswith('/')]
					restored = 0
					skipped = 0
					for arc_name in entries:
						rel_path = arc_name[len('private_files/'):]
						if not rel_path:
							continue
						dest_path = os.path.join(dest_dir, rel_path)
						os.makedirs(os.path.dirname(dest_path), exist_ok=True)
						if os.path.exists(dest_path):
							skipped += 1
							continue
						try:
							with zf.open(arc_name) as src, open(dest_path, 'wb') as dst:
								dst.write(src.read())
							restored += 1
						except Exception as fe:
							logger.warning(f"Restore: skipping private file {arc_name}: {fe}")
					restore_log.append({
						"doctype": "Private Files",
						"status": "success",
						"message": f"Restored {restored} files, skipped {skipped} (already exist)"
					})
					success_count += 1
				except Exception as e:
					restore_log.append({"doctype": "Private Files", "status": "error", "message": str(e)})
					error_count += 1
					safe_log_error(f"Restore private_files failed: {e}", "Site Restore")

			# ── public_files ─────────────────────────────────────────────
			if 'public_files' in site_components:
				if job_id:
					update_job_progress(job_id, 'Restoring public files...')
				try:
					dest_dir = frappe.get_site_path('public', 'files')
					os.makedirs(dest_dir, exist_ok=True)
					entries = [n for n in names if n.startswith('public_files/') and not n.endswith('/')]
					restored = 0
					skipped = 0
					for arc_name in entries:
						rel_path = arc_name[len('public_files/'):]
						if not rel_path:
							continue
						dest_path = os.path.join(dest_dir, rel_path)
						os.makedirs(os.path.dirname(dest_path), exist_ok=True)
						if os.path.exists(dest_path):
							skipped += 1
							continue
						try:
							with zf.open(arc_name) as src, open(dest_path, 'wb') as dst:
								dst.write(src.read())
							restored += 1
						except Exception as fe:
							logger.warning(f"Restore: skipping public file {arc_name}: {fe}")
					restore_log.append({
						"doctype": "Public Files",
						"status": "success",
						"message": f"Restored {restored} files, skipped {skipped} (already exist)"
					})
					success_count += 1
				except Exception as e:
					restore_log.append({"doctype": "Public Files", "status": "error", "message": str(e)})
					error_count += 1
					safe_log_error(f"Restore public_files failed: {e}", "Site Restore")

	except Exception as e:
		safe_log_error(f"Restore site components failed: {e}", "Site Restore")
		return {"success": False, "restore_log": restore_log,
				"summary": {"success": success_count, "errors": error_count + 1}}

	return {"success": True, "restore_log": restore_log,
			"summary": {"success": success_count, "errors": error_count}}


def restore_json_backup(file_bytes, filename, selected_doctypes=None, job_id=None):
	"""Restore JSON backup file with dependency-aware ordering."""
	try:
		if job_id:
			update_job_progress(job_id, 'Extracting backup data...')

		zip_buffer = BytesIO(file_bytes)
		with zipfile.ZipFile(zip_buffer, 'r') as zf:
			backup_data = json.loads(zf.read('backup_data.json').decode('utf-8'))

		restore_log = []
		success_count = 0
		error_count = 0

		doctypes_in_backup = [dt["doctype"] for dt in backup_data.get("doctypes", [])]

		if selected_doctypes:
			doctypes_to_restore = [dt for dt in doctypes_in_backup if dt in selected_doctypes]
		else:
			doctypes_to_restore = doctypes_in_backup

		if job_id:
			update_job_progress(job_id, 'Analyzing dependencies and determining restore order...')

		sorted_doctypes = topological_sort(doctypes_to_restore)

		restore_log.append({
			"doctype": "System",
			"status": "info",
			"message": f"Restore order: {' → '.join(sorted_doctypes)}"
		})

		doctype_data_map = {dt["doctype"]: dt for dt in backup_data.get("doctypes", [])}

		for idx, doctype_name in enumerate(sorted_doctypes, 1):
			if job_id:
				update_job_progress(job_id, f'Restoring {doctype_name} ({idx}/{len(sorted_doctypes)})...')

			dt_data = doctype_data_map.get(doctype_name)
			if not dt_data:
				continue

			try:
				if not frappe.db.exists("DocType", doctype_name):
					restore_log.append({"doctype": doctype_name, "status": "warning",
										"message": "DocType doesn't exist. Creating from backup..."})
					try:
						doctype_def = dt_data["definition"]
						dt_doc = frappe.get_doc(doctype_def)
						dt_doc.insert()
						frappe.db.commit()
						restore_log.append({"doctype": doctype_name, "status": "success",
											"message": "DocType created successfully"})
					except Exception as e:
						restore_log.append({"doctype": doctype_name, "status": "error",
											"message": f"Failed to create DocType: {str(e)}"})
						error_count += 1
						continue

				records = dt_data.get("records", [])
				imported_count = 0
				skipped_count = 0
				record_errors = 0

				for record in records:
					try:
						doc_name = record.get("name")
						if frappe.db.exists(doctype_name, doc_name):
							skipped_count += 1
							continue
						record.pop("owner", None)
						record.pop("modified_by", None)
						record.pop("creation", None)
						record.pop("modified", None)
						doc = frappe.get_doc(record)
						doc.insert()
						imported_count += 1
					except Exception as e:
						record_errors += 1
						safe_log_error(
							f"Error importing {doctype_name} - {record.get('name')}: {str(e)}"
						)

				frappe.db.commit()

				if record_errors == 0:
					restore_log.append({
						"doctype": doctype_name, "status": "success",
						"message": f"Imported {imported_count} records, Skipped {skipped_count} (already exist)",
						"imported": imported_count, "skipped": skipped_count
					})
					success_count += 1
				else:
					restore_log.append({
						"doctype": doctype_name, "status": "partial",
						"message": f"Imported {imported_count} records, Skipped {skipped_count}, Errors {record_errors}",
						"imported": imported_count, "skipped": skipped_count, "errors": record_errors
					})
					error_count += 1

			except Exception as e:
				safe_log_error(f"Error restoring {doctype_name}: {str(e)}")
				restore_log.append({"doctype": doctype_name, "status": "error", "message": str(e)})
				error_count += 1

		return {
			"success": True,
			"restore_log": restore_log,
			"summary": {"total_doctypes": len(restore_log), "success": success_count, "errors": error_count}
		}

	except Exception as e:
		safe_log_error(f"Error in restore_json_backup: {str(e)}")
		return {"success": False, "error": str(e)}


def restore_sql_backup(file_bytes, filename, selected_doctypes=None, job_id=None):
	"""Restore SQL backup file."""
	try:
		if job_id:
			update_job_progress(job_id, 'Parsing SQL backup...')

		sql_content = file_bytes.decode('utf-8')
		restore_log = []
		success_count = 0
		error_count = 0

		if selected_doctypes:
			restore_log.append({
				"doctype": "System",
				"status": "warning",
				"message": "SQL restore does not support selective restore. All data will be restored. Use JSON format for selective restore."
			})

		statements = []
		current_statement = []

		for line in sql_content.split('\n'):
			line = line.strip()
			if not line or line.startswith('--'):
				continue
			current_statement.append(line)
			if line.endswith(';'):
				statements.append('\n'.join(current_statement))
				current_statement = []

		try:
			for statement in statements:
				if statement.strip():
					doctype_name = None
					if any(kw in statement.upper() for kw in ('DROP TABLE', 'CREATE TABLE', 'INSERT INTO')):
						import re
						match = re.search(r'`tab([^`]+)`', statement)
						if match:
							doctype_name = match.group(1)
					try:
						frappe.db.sql(statement)
					except Exception as e:
						error_msg = f"Error with {doctype_name}: {str(e)}" if doctype_name else f"SQL error: {str(e)}"
						safe_log_error(error_msg)
						restore_log.append({
							"doctype": doctype_name or "Unknown",
							"status": "error",
							"message": error_msg
						})
						error_count += 1

			frappe.db.commit()

			doctypes_info = parse_sql_file(file_bytes, filename)
			for dt in doctypes_info.get("doctypes", []):
				has_error = any(log["doctype"] == dt["doctype"] and log["status"] == "error"
							   for log in restore_log)
				if not has_error:
					restore_log.append({
						"doctype": dt["doctype"],
						"status": "success",
						"message": f"SQL statements executed ({dt['record_count']} records)"
					})
					success_count += 1

			return {
				"success": True,
				"restore_log": restore_log,
				"summary": {"total_doctypes": len(restore_log), "success": success_count, "errors": error_count}
			}

		except Exception as e:
			frappe.db.rollback()
			safe_log_error(f"Error executing SQL backup: {str(e)}")
			return {"success": False, "error": str(e)}

	except Exception as e:
		safe_log_error(f"Error in restore_sql_backup: {str(e)}")
		return {"success": False, "error": str(e)}
