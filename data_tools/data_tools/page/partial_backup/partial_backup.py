# -*- coding: utf-8 -*-
# Copyright (c) 2025, Admin and contributors
# For license information, please see license.txt

import frappe
import json
import os
from frappe import _
import zipfile
from io import BytesIO, StringIO
import base64
import uuid
from frappe.utils.background_jobs import enqueue
import logging
import csv
import tempfile
from data_tools.data_tools.doctype_dependencies import (
	get_dependency_summary,
	get_dependency_graph,
	topological_sort
)

logger = logging.getLogger(__name__)

# Valid site-level backup components (shared constant)
# Note: database_backup is intentionally excluded — doctype SQL export covers database data.
FULL_BACKUP_COMPONENTS = ['site_config', 'private_files', 'public_files']


def safe_log_error(message, title="Error"):
	"""Log an error safely, truncating message to avoid CharacterLengthExceededError.
	Frappe's Error Log 'Title' field has a max of 140 characters.
	"""
	try:
		truncated = str(message)[:140] if len(str(message)) > 140 else str(message)
		frappe.log_error(truncated, title)
	except Exception:
		# Last resort: use Python logger so the original error is never lost
		logger.error(f"[{title}] {message}")


def save_backup_job_to_db(job_id, job_data):
	"""Save backup job information to database for persistence across cache expiration

	Args:
		job_id: Unique job identifier
		job_data: Dictionary containing job information
	"""
	try:
		# Check if record exists
		existing = frappe.db.sql("""
			SELECT name FROM `tabSingles`
			WHERE doctype = 'Backup Job Data'
			AND field = %s
		""", (job_id,))

		# Convert job_data to JSON string for storage
		job_json = json.dumps(job_data, default=str)

		if existing:
			# Update existing record
			frappe.db.sql("""
				UPDATE `tabSingles`
				SET value = %s
				WHERE doctype = 'Backup Job Data'
				AND field = %s
			""", (job_json, job_id))
		else:
			# Insert new record
			frappe.db.sql("""
				INSERT INTO `tabSingles` (doctype, field, value)
				VALUES ('Backup Job Data', %s, %s)
			""", (job_id, job_json))

		# Note: Don't commit here - let the caller handle transaction management
		logger.info(f"Saved backup job {job_id} to database (commit pending)")
	except Exception as e:
		logger.error(f"Error saving backup job to database: {str(e)}")
		# Don't raise - this is a best-effort persistence mechanism


def get_backup_job_from_db(job_id):
	"""Retrieve backup job information from database

	Args:
		job_id: Unique job identifier

	Returns:
		dict: Job information or None if not found
	"""
	try:
		result = frappe.db.sql("""
			SELECT value FROM `tabSingles`
			WHERE doctype = 'Backup Job Data'
			AND field = %s
		""", (job_id,), as_dict=False)

		if result and len(result) > 0:
			job_json = result[0][0]
			job_data = json.loads(job_json)
			logger.info(f"Retrieved backup job {job_id} from database")
			return job_data
		else:
			logger.info(f"Backup job {job_id} not found in database")
			return None
	except Exception as e:
		logger.error(f"Error retrieving backup job from database: {str(e)}")
		return None


@frappe.whitelist()
def get_all_doctypes():
	"""Get all DocTypes with their modules for filtering"""
	doctypes = frappe.db.sql("""
		SELECT
			name,
			module,
			COALESCE(custom, 0) as is_custom,
			COALESCE(issingle, 0) as is_single
		FROM `tabDocType`
		WHERE
			istable = 0
		ORDER BY module, name
	""", as_dict=True)

	return doctypes


@frappe.whitelist()
def get_modules():
	"""Get unique modules for filtering"""
	modules = frappe.db.sql("""
		SELECT DISTINCT module
		FROM `tabDocType`
		WHERE istable = 0
		ORDER BY module
	""", as_list=True)

	return [m[0] for m in modules if m[0]]


@frappe.whitelist()
def get_apps():
	"""Get all installed apps for filtering"""
	apps = frappe.get_installed_apps()
	return apps


@frappe.whitelist()
def get_doctype_fields(doctype):
	"""Get all fields for a specific DocType

	Args:
		doctype: Name of the DocType

	Returns:
		list: List of field names with their labels
	"""
	try:
		meta = frappe.get_meta(doctype)
		fields = []

		# Add standard fields
		standard_fields = [
			{'fieldname': 'name', 'label': 'ID/Name'},
			{'fieldname': 'owner', 'label': 'Owner'},
			{'fieldname': 'creation', 'label': 'Creation'},
			{'fieldname': 'modified', 'label': 'Modified'},
			{'fieldname': 'modified_by', 'label': 'Modified By'},
			{'fieldname': 'docstatus', 'label': 'Document Status'}
		]

		# Add custom fields from DocType
		for field in meta.fields:
			if field.fieldtype not in ['Table', 'Section Break', 'Column Break', 'Tab Break', 'HTML', 'Button']:
				fields.append({
					'fieldname': field.fieldname,
					'label': field.label or field.fieldname,
					'fieldtype': field.fieldtype
				})

		# Combine and return
		all_fields = standard_fields + fields
		return all_fields

	except Exception as e:
		safe_log_error(f"Error getting fields for {doctype}: {str(e)}")
		return []


@frappe.whitelist()
def get_doctypes_by_app(app_names):
	"""Get all DocTypes belonging to specific app(s)

	Args:
		app_names: String (single app) or JSON array of app names
	"""
	if not app_names:
		return get_all_doctypes()

	# Parse app_names if it's a JSON string
	if isinstance(app_names, str):
		try:
			# Try to parse as JSON first
			parsed = json.loads(app_names)
			if isinstance(parsed, list):
				app_names = parsed
			else:
				app_names = [str(parsed)]
		except (json.JSONDecodeError, ValueError):
			# If it's not JSON, treat it as a single app name
			app_names = [app_names]

	# Ensure it's a list
	if not isinstance(app_names, list):
		app_names = [app_names]

	# Log for debugging
	logger.info(f"Getting DocTypes for apps: {app_names}")

	# Get modules for all selected apps
	all_modules = []
	for app_name in app_names:
		try:
			app_modules = frappe.get_module_list(app_name)
			logger.info(f"App '{app_name}' has modules: {app_modules}")
			all_modules.extend(app_modules)
		except Exception as e:
			# If we can't get modules for the app, skip it
			logger.warning(f"Error getting modules for app '{app_name}': {str(e)}")
			continue

	# Remove duplicates
	all_modules = list(set(all_modules))

	logger.info(f"Total unique modules: {len(all_modules)}")

	if not all_modules:
		logger.warning("No modules found for selected apps")
		return []

	doctypes = frappe.db.sql("""
		SELECT
			name,
			module,
			COALESCE(custom, 0) as is_custom,
			COALESCE(issingle, 0) as is_single
		FROM `tabDocType`
		WHERE
			istable = 0
			AND module IN %(modules)s
		ORDER BY module, name
	""", {"modules": all_modules}, as_dict=True)

	logger.info(f"Found {len(doctypes)} DocTypes")

	return doctypes


@frappe.whitelist()
def get_doctype_dependencies(doctypes):
	"""Get dependency information for selected DocTypes

	Args:
		doctypes: List of DocType names or JSON string

	Returns:
		dict: Dependency summary including all dependent DocTypes
	"""
	if isinstance(doctypes, str):
		doctypes = json.loads(doctypes)

	if not doctypes or not isinstance(doctypes, list):
		return {
			'selected_doctypes': [],
			'selected_count': 0,
			'dependencies_by_doctype': {},
			'all_new_dependencies': [],
			'new_dependency_count': 0,
			'total_with_dependencies': 0,
			'has_dependencies': False
		}

	return get_dependency_summary(doctypes)


@frappe.whitelist()
def get_dependency_graph_data(doctypes):
	"""Get dependency graph data for visualization

	Args:
		doctypes: List of DocType names or JSON string

	Returns:
		dict: Graph data with nodes and edges
	"""
	if isinstance(doctypes, str):
		doctypes = json.loads(doctypes)

	if not doctypes or not isinstance(doctypes, list):
		return {'nodes': [], 'edges': [], 'selected_count': 0, 'dependency_count': 0, 'total_count': 0}

	return get_dependency_graph(doctypes)


@frappe.whitelist()
def sort_doctypes_by_dependencies(doctypes):
	"""Sort DocTypes in correct order based on dependencies

	Args:
		doctypes: List of DocType names or JSON string

	Returns:
		list: Sorted list of DocTypes
	"""
	if isinstance(doctypes, str):
		doctypes = json.loads(doctypes)

	if not doctypes or not isinstance(doctypes, list):
		return []

	return topological_sort(doctypes)


@frappe.whitelist()
def create_partial_backup(doctypes, export_format='json', include_files=False, field_transformations=None, table_transformations=None):
	"""Create a partial backup of selected DocTypes

	Args:
		doctypes: List of DocType names to backup
		export_format: 'json' or 'sql' (default: 'json')
		include_files: Boolean to include file attachments (default: False)
		field_transformations: Optional list of field transformation rules (JSON string or list)
			Format: [{"doctype": "Employee", "field": "company", "old_value": "Test", "new_value": "caratred"}]
		table_transformations: Optional list of table name transformation rules (JSON string or list)
			Format: [{"old_table_name": "tabCompeny", "new_table_name": "tabCompany"}]
	"""
	if isinstance(doctypes, str):
		doctypes = json.loads(doctypes)

	if not doctypes or not isinstance(doctypes, list) or len(doctypes) == 0:
		frappe.throw(_("Please select at least one DocType"))

	# Convert include_files to boolean
	if isinstance(include_files, str):
		include_files = include_files.lower() in ['true', '1', 'yes']

	# Parse field_transformations if it's a JSON string
	if isinstance(field_transformations, str):
		try:
			field_transformations = json.loads(field_transformations)
		except (json.JSONDecodeError, ValueError):
			field_transformations = None

	# Parse table_transformations if it's a JSON string
	if isinstance(table_transformations, str):
		try:
			table_transformations = json.loads(table_transformations)
		except (json.JSONDecodeError, ValueError):
			table_transformations = None

	if export_format == 'sql':
		return create_sql_backup(doctypes, include_files, None, field_transformations, table_transformations)
	elif export_format == 'csv':
		return create_csv_backup(doctypes, include_files, None, field_transformations)
	else:
		return create_json_backup(doctypes, include_files, None, field_transformations, table_transformations)


@frappe.whitelist()
def create_fast_backup(doctypes, include_site_components=False):
	"""Create a FAST backup with NO tracking, NO transformations, NO background jobs

	This is a synchronous, immediate backup that completes in seconds.
	Perfect for quick exports without overhead.

	Args:
		doctypes: List of DocType names or JSON string
		include_site_components: Boolean to include site_config, private_files, public_files

	Returns:
		dict: Contains file data for immediate download
	"""
	try:
		# Parse doctypes
		if isinstance(doctypes, str):
			try:
				doctypes = json.loads(doctypes)
			except (json.JSONDecodeError, ValueError):
				doctypes = []

		# Parse include_site_components
		if isinstance(include_site_components, str):
			include_site_components = include_site_components.lower() in ['true', '1', 'yes']

		if not doctypes or not isinstance(doctypes, list) or len(doctypes) == 0:
			frappe.throw(_("Please select at least one DocType"))

		logger.info(f"Fast backup starting for {len(doctypes)} doctypes")

		# Generate filename
		timestamp = frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')
		sql_filename = f"database_backup.sql"
		zip_filename = f"fast_backup_{timestamp}.zip"

		# Build SQL dump using frappe.db
		sql_content = []

		# Add header
		sql_content.append("-- Frappe Fast Backup")
		sql_content.append(f"-- Generated: {timestamp}")
		sql_content.append(f"-- Database: {frappe.conf.db_name}")
		sql_content.append(f"-- Tables: {', '.join(doctypes)}")
		sql_content.append("")
		sql_content.append("SET FOREIGN_KEY_CHECKS=0;")
		sql_content.append("")

		total_records = 0

		# Export each table
		for doctype in doctypes:
			table_name = f"tab{doctype}"

			try:
				# Get table structure
				create_table = frappe.db.sql(f"SHOW CREATE TABLE `{table_name}`", as_dict=True)
				if create_table:
					sql_content.append(f"-- Table: {table_name}")
					sql_content.append(f"DROP TABLE IF EXISTS `{table_name}`;")
					sql_content.append(create_table[0]['Create Table'] + ";")
					sql_content.append("")

				# Get table data
				data = frappe.db.sql(f"SELECT * FROM `{table_name}`", as_dict=True)

				if data:
					total_records += len(data)

					# Build INSERT statements (batch them for efficiency)
					batch_size = 100
					for i in range(0, len(data), batch_size):
						batch = data[i:i+batch_size]

						if batch:
							# Get column names from first row
							columns = list(batch[0].keys())
							col_string = ', '.join([f"`{col}`" for col in columns])

							# Build values
							values_list = []
							for row in batch:
								values = []
								for col in columns:
									val = row[col]
									if val is None:
										values.append('NULL')
									elif isinstance(val, (int, float)):
										values.append(str(val))
									else:
										# Escape single quotes and wrap in quotes
										escaped = str(val).replace("'", "''").replace("\\", "\\\\")
										values.append(f"'{escaped}'")
								values_list.append(f"({', '.join(values)})")

							insert_stmt = f"INSERT INTO `{table_name}` ({col_string}) VALUES\n"
							insert_stmt += ',\n'.join(values_list) + ";"
							sql_content.append(insert_stmt)
							sql_content.append("")

				logger.info(f"Exported {table_name}: {len(data)} rows")

			except Exception as e:
				logger.warning(f"Skipping {table_name}: {str(e)}")
				continue

		# Add footer
		sql_content.append("SET FOREIGN_KEY_CHECKS=1;")
		sql_content.append(f"-- Total records: {total_records}")

		# Join all SQL statements
		sql_text = '\n'.join(sql_content)

		# Compress SQL
		import gzip
		sql_compressed = gzip.compress(sql_text.encode('utf-8'))

		# Get site config
		site_config = frappe.get_site_config()
		site_config_json = json.dumps(site_config, indent=2, default=str)

		# Create ZIP file containing SQL dump and optionally site components
		from io import BytesIO
		zip_buffer = BytesIO()

		total_files = 0

		with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
			# Add compressed SQL dump
			zf.writestr(sql_filename + '.gz', sql_compressed)
			logger.info(f"Added SQL dump to ZIP: {len(sql_compressed)} bytes")

			# Add site config
			zf.writestr('site_config/site_config.json', site_config_json)
			logger.info("Added site_config.json to ZIP")

			# Add site components if requested
			if include_site_components:
				logger.info("Including site components (private and public files)...")

				# Add private files
				try:
					priv_dir = frappe.get_site_path('private', 'files')
					_SKIP_DIRS = {'partial_backups', 'downloads'}  # Skip our own backups

					if os.path.isdir(priv_dir):
						for root, dirs, files in os.walk(priv_dir):
							# Skip excluded directories
							dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]

							for fname in files:
								fpath = os.path.join(root, fname)
								try:
									arcname = os.path.join('private_files', os.path.relpath(fpath, priv_dir))
									zf.write(fpath, arcname)
									total_files += 1
								except Exception as fe:
									logger.warning(f"Skipping private file {fpath}: {fe}")

					logger.info(f"Added {total_files} private files")
				except Exception as e:
					logger.warning(f"Error adding private files: {e}")

				# Add public files
				try:
					pub_dir = frappe.get_site_path('public', 'files')
					pub_file_count = 0

					if os.path.isdir(pub_dir):
						for root, dirs, files in os.walk(pub_dir):
							for fname in files:
								fpath = os.path.join(root, fname)
								try:
									arcname = os.path.join('public_files', os.path.relpath(fpath, pub_dir))
									zf.write(fpath, arcname)
									pub_file_count += 1
									total_files += 1
								except Exception as fe:
									logger.warning(f"Skipping public file {fpath}: {fe}")

					logger.info(f"Added {pub_file_count} public files")
				except Exception as e:
					logger.warning(f"Error adding public files: {e}")

		# Get ZIP data
		zip_data = zip_buffer.getvalue()

		# Encode to base64
		file_data = base64.b64encode(zip_data).decode()

		components_msg = f" + {total_files} files" if include_site_components else " + site_config"
		logger.info(f"Fast backup completed: {len(doctypes)} tables, {total_records} records, {len(zip_data)} bytes{components_msg}")

		return {
			'success': True,
			'file_data': file_data,
			'filename': zip_filename,
			'total_doctypes': len(doctypes),
			'total_records': total_records,
			'total_files': total_files,
			'file_size': len(zip_data)
		}

	except Exception as e:
		logger.error(f"Fast backup error: {str(e)}")
		import traceback
		logger.error(traceback.format_exc())
		frappe.throw(_("Fast backup failed: {0}").format(str(e)))


@frappe.whitelist()
def start_backup_job(doctypes, export_format='json', include_files=False, field_transformations=None, table_transformations=None, site_components=None):
	"""Start a background job for backup creation

	Args:
		doctypes: List of DocType names to backup (may be empty when only site_components selected)
		export_format: 'json', 'sql', or 'csv' (default: 'json')
		include_files: Boolean to include file attachments (default: False)
		field_transformations: Optional list of field transformation rules (JSON string or list)
		table_transformations: Optional list of table name transformation rules (JSON string or list)
		site_components: Optional list of site components to include
		    (subset of ['site_config','database_backup','private_files','public_files'])

	Returns:
		dict: Contains job_id for tracking
	"""
	try:
		logger.info(f"start_backup_job called with doctypes={doctypes}, format={export_format}")

		if isinstance(doctypes, str):
			try:
				doctypes = json.loads(doctypes)
			except (json.JSONDecodeError, ValueError):
				doctypes = []

		if isinstance(site_components, str):
			try:
				site_components = json.loads(site_components)
			except (json.JSONDecodeError, ValueError):
				site_components = []

		site_components = [c for c in (site_components or []) if c in FULL_BACKUP_COMPONENTS]

		if not doctypes and not site_components:
			frappe.throw(_("Please select at least one DocType or site component"))

		# Convert include_files to boolean
		if isinstance(include_files, str):
			include_files = include_files.lower() in ['true', '1', 'yes']

		# Parse field_transformations if it's a JSON string
		if isinstance(field_transformations, str):
			try:
				field_transformations = json.loads(field_transformations)
			except (json.JSONDecodeError, ValueError):
				field_transformations = None

		# Parse table_transformations if it's a JSON string
		if isinstance(table_transformations, str):
			try:
				table_transformations = json.loads(table_transformations)
			except (json.JSONDecodeError, ValueError):
				table_transformations = None

		# Generate unique job ID
		job_id = str(uuid.uuid4())

		# Store job metadata in cache
		job_data = {
			'status': 'queued',
			'progress': 'Starting backup...',
			'doctypes': doctypes,
			'export_format': export_format,
			'include_files': include_files,
			'field_transformations': field_transformations,
			'table_transformations': table_transformations,
			'site_components': site_components or [],
			'created_by': frappe.session.user,
			'created_at': frappe.utils.now()
		}
		# Extended cache expiration to match job timeout (12 hours + 2 hour buffer = 14 hours)
		frappe.cache().set_value(f'backup_job_{job_id}', json.dumps(job_data), expires_in_sec=50400)

		# Enqueue the backup job with extended timeout for very large datasets
		logger.info(f"Enqueueing backup job {job_id} to 'long' queue")
		enqueue(
			method='data_tools.data_tools.page.partial_backup.partial_backup.execute_backup_job',
			queue='long',
			timeout=43200,
			backup_job_id=job_id,
			doctypes=doctypes,
			export_format=export_format,
			include_files=include_files,
			field_transformations=field_transformations,
			table_transformations=table_transformations,
			site_components=site_components or []
		)

		logger.info(f"Backup job {job_id} enqueued successfully")
		return {
			'job_id': job_id,
			'status': 'queued'
		}

	except Exception as e:
		logger.error(f"Error in start_backup_job: {str(e)}")
		import traceback
		logger.error(traceback.format_exc())
		safe_log_error(f"Backup job start failed: {str(e)}", "Backup Start Error")
		frappe.throw(_("Error starting backup: {0}").format(str(e)))


def execute_backup_job(backup_job_id, doctypes, export_format='json', include_files=False, field_transformations=None, table_transformations=None, site_components=None):
	"""Execute the backup job in background

	Args:
		backup_job_id: Unique job identifier
		doctypes: List of DocType names to backup (may be empty)
		export_format: 'json', 'sql', or 'csv'
		include_files: Boolean to include file attachments
		field_transformations: Optional list of field transformation rules
		table_transformations: Optional list of table name transformation rules
		site_components: Optional list of site-level components to append to zip
	"""
	site_components = site_components or []

	try:
		# Get job data to retrieve user
		job_data = json.loads(frappe.cache().get_value(f'backup_job_{backup_job_id}') or '{}')

		# Set user context for the background job
		if job_data.get('created_by'):
			frappe.set_user(job_data.get('created_by'))

		# Update job status to running
		job_data['status'] = 'running'
		job_data['progress'] = 'Initializing backup...'
		frappe.cache().set_value(f'backup_job_{backup_job_id}', json.dumps(job_data), expires_in_sec=50400)

		backup_dir = frappe.get_site_path('private', 'files', 'partial_backups')
		os.makedirs(backup_dir, exist_ok=True)

		# ── DocType backup ────────────────────────────────────────────────
		if doctypes:
			# Initialize per-doctype status tracking
			initialize_all_doctype_status(backup_job_id, doctypes, site_components)

			# Create backup using optimized method
			if export_format == 'sql':
				# Use FAST backup method leveraging Frappe's mysqldump for speed
				# This is 10-100x faster than the old row-by-row approach
				try:
					logger.info(f"Using FAST SQL backup method (mysqldump-based)")
					result = create_sql_backup_fast(doctypes, include_files, backup_job_id, field_transformations, table_transformations)

					# Fast method returns file already in correct location with job_id prefix
					raw_file_path = result['file_path']  # Full path: /path/to/partial_backups/{job_id}_filename.sql.gz
					raw_filename = result['filename']     # Just filename: filename.sql.gz (no job_id prefix)

					# File is already on disk in the right location, no need to write
					logger.info(f"Fast backup created at: {raw_file_path}")

				except Exception as fast_err:
					# Fallback to old method if fast method fails
					logger.warning(f"Fast backup failed, falling back to old method: {str(fast_err)}")
					import traceback
					logger.error(traceback.format_exc())

					result = create_sql_backup(doctypes, include_files, backup_job_id, field_transformations, table_transformations)

					# Old method returns base64 data
					raw_filename = result['filename']
					raw_file_path = os.path.join(backup_dir, f"{backup_job_id}_{raw_filename}")
					file_content = base64.b64decode(result['file_data'])
					with open(raw_file_path, 'wb') as f:
						f.write(file_content)

			elif export_format == 'csv':
				result = create_csv_backup(doctypes, include_files, backup_job_id, field_transformations)

				# Save backup file to disk
				raw_filename = result['filename']
				raw_file_path = os.path.join(backup_dir, f"{backup_job_id}_{raw_filename}")
				file_content = base64.b64decode(result['file_data'])
				with open(raw_file_path, 'wb') as f:
					f.write(file_content)

			else:  # JSON format
				result = create_json_backup(doctypes, include_files, backup_job_id, field_transformations, table_transformations)

				# Save backup file to disk
				raw_filename = result['filename']
				raw_file_path = os.path.join(backup_dir, f"{backup_job_id}_{raw_filename}")
				file_content = base64.b64decode(result['file_data'])
				with open(raw_file_path, 'wb') as f:
					f.write(file_content)

			if not os.path.exists(raw_file_path):
				raise Exception(f"Failed to create backup file at {raw_file_path}")

			# If site_components are requested but the backup is a raw .sql file (not a zip),
			# wrap it in a zip so we can append site components as folders inside it.
			if site_components and not raw_filename.endswith(".zip"):
				zip_filename = raw_filename.rsplit(".", 1)[0] + ".zip"
				file_path = os.path.join(backup_dir, f"{backup_job_id}_{zip_filename}")
				with zipfile.ZipFile(file_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
					zf.write(raw_file_path, raw_filename)
				os.remove(raw_file_path)
				filename = zip_filename
				logger.info(f"Wrapped {raw_filename} into zip {zip_filename} for site component append")
			else:
				file_path = raw_file_path
				filename = raw_filename

			total_doctypes = result['total_doctypes']
			total_records = result['total_records']
		else:
			# Site-components-only backup: create a minimal zip
			initialize_all_doctype_status(backup_job_id, [], site_components)
			filename = f"site_backup_{backup_job_id[:8]}.zip"
			file_path = os.path.join(backup_dir, f"{backup_job_id}_{filename}")
			# Create empty zip; site components will be added below
			with zipfile.ZipFile(file_path, 'w', zipfile.ZIP_DEFLATED, allowZip64=True):
				pass
			total_doctypes = 0
			total_records = 0

		# ── Site-component append ─────────────────────────────────────────
		if site_components:
			job_data['progress'] = 'Adding site components...'
			frappe.cache().set_value(f'backup_job_{backup_job_id}', json.dumps(job_data), expires_in_sec=50400)
			_append_site_components_to_zip(file_path, site_components, backup_job_id)

		file_size = os.path.getsize(file_path)
		logger.info(f"Backup job {backup_job_id} completed. File: {file_path} ({file_size} bytes)")

		# Final status sweep: mark any remaining 'pending' or 'processing' entries as 'completed'
		# (catches cases where individual status updates were dropped)
		try:
			status_key = f'backup_job_{backup_job_id}_status'
			sweep_data = frappe.cache().get_value(status_key)
			if sweep_data:
				sweep_obj = json.loads(sweep_data)
				changed = False
				swept_states = []
				for entry in sweep_obj.get('doctypes', []):
					# Only sweep DocTypes, not site components (which have 'type' == 'site_component')
					entry_type = entry.get('type', 'doctype')
					if entry_type == 'doctype' and entry['status'] in ['pending', 'processing']:
						old_status = entry['status']
						entry['status'] = 'completed'
						entry['updated_at'] = frappe.utils.now()
						changed = True
						swept_states.append(f"{entry['doctype']}:{old_status}")
				if changed:
					frappe.cache().set_value(status_key, json.dumps(sweep_obj), expires_in_sec=50400)
					logger.info(f"Backup job {backup_job_id}: swept {len(swept_states)} entries to completed: {', '.join(swept_states)}")
		except Exception as sweep_err:
			logger.warning(f"Final status sweep failed: {sweep_err}")

		# Update job status to completed
		job_data['status'] = 'completed'
		job_data['progress'] = 'Backup completed successfully'
		job_data['file_path'] = file_path
		job_data['filename'] = filename
		job_data['total_doctypes'] = total_doctypes
		job_data['total_records'] = total_records
		job_data['total_files'] = result.get('total_files', 0) if doctypes else 0
		job_data['completed_at'] = frappe.utils.now()

		# Save to cache with extended expiration (14 hours)
		cache_key = f'backup_job_{backup_job_id}'
		cache_value = json.dumps(job_data)
		frappe.cache().set_value(cache_key, cache_value, expires_in_sec=50400)

		# Verify cache was set
		verify = frappe.cache().get_value(cache_key)
		if not verify:
			logger.error(f"Failed to set cache for {cache_key}")
			safe_log_error(f"Cache Error: {cache_key}", "Backup Cache Failed")

		# IMPORTANT: Store job metadata in database for persistence (survives page refresh and cache expiration)
		try:
			save_backup_job_to_db(backup_job_id, job_data)
			logger.info(f"Backup job {backup_job_id} metadata saved to database")
		except Exception as db_save_err:
			logger.error(f"Failed to save job metadata to database: {str(db_save_err)}")
			# Non-fatal - continue with commit

		try:
			frappe.db.commit()
			logger.info(f"Backup job {backup_job_id} transaction committed successfully")
		except Exception as commit_err:
			logger.error(f"Database commit failed for job {backup_job_id}: {str(commit_err)}")
			# Try to rollback
			try:
				frappe.db.rollback()
				logger.info("Database rolled back successfully")
			except:
				pass

		# Final success log
		logger.info(f"════════════════════════════════════════════════════════════")
		logger.info(f"✓ Backup job {backup_job_id} COMPLETED SUCCESSFULLY")
		logger.info(f"  File: {file_path}")
		logger.info(f"  Size: {file_size / (1024*1024):.2f} MB")
		logger.info(f"  Status set to: completed")
		logger.info(f"════════════════════════════════════════════════════════════")

	except Exception as e:
		# Always update job status to failed first, then attempt logging.
		# This ordering ensures the UI reflects the failure even if log_error itself fails.
		try:
			job_data = json.loads(frappe.cache().get_value(f'backup_job_{backup_job_id}') or '{}')
			job_data['status'] = 'failed'
			job_data['error'] = str(e)[:500]  # cap stored error to avoid cache bloat
			job_data['failed_at'] = frappe.utils.now()
			frappe.cache().set_value(f'backup_job_{backup_job_id}', json.dumps(job_data), expires_in_sec=50400)

			# Store failed job in database as well
			save_backup_job_to_db(backup_job_id, job_data)

			frappe.db.commit()
		except Exception as cache_err:
			logger.error(f"Backup job {backup_job_id}: failed to update cache after error: {cache_err}")
		# Log the original error (safe_log_error truncates to avoid CharacterLengthExceededError)
		safe_log_error(f"Backup job {backup_job_id} failed: {str(e)}", "Backup Job Error")


@frappe.whitelist()
def get_job_status(job_id):
	"""Get the status of a backup job

	Args:
		job_id: Unique job identifier

	Returns:
		dict: Job status information
	"""
	# Try cache first (for real-time updates during backup)
	job_data = frappe.cache().get_value(f'backup_job_{job_id}')

	if job_data:
		job_info = json.loads(job_data)
	else:
		# If not in cache, check database (for persistence after page refresh)
		job_info = get_backup_job_from_db(job_id)

		if not job_info:
			return {
				'status': 'not_found',
				'error': 'Job not found or expired'
			}

	return {
		'status': job_info.get('status'),
		'progress': job_info.get('progress'),
		'error': job_info.get('error'),
		'total_doctypes': job_info.get('total_doctypes'),
		'total_records': job_info.get('total_records'),
		'total_files': job_info.get('total_files', 0),
		'file_path': job_info.get('file_path'),
		'filename': job_info.get('filename'),
		'completed_at': job_info.get('completed_at')
	}


@frappe.whitelist()
def get_active_backup_jobs():
	"""Get all active (running or queued) backup jobs for the current user

	Returns:
		list: List of active backup jobs with their status
	"""
	try:
		# Get all backup jobs from database for current user
		results = frappe.db.sql("""
			SELECT field as job_id, value as job_data
			FROM `tabSingles`
			WHERE doctype = 'Backup Job Data'
		""", as_dict=True)

		active_jobs = []
		current_user = frappe.session.user

		for row in results:
			try:
				job_id = row.get('job_id')
				job_data_json = row.get('job_data')
				job_data = json.loads(job_data_json)

				# Only return jobs for current user that are still running or queued
				if job_data.get('created_by') == current_user:
					status = job_data.get('status')
					# Include queued, running jobs, and recently completed/failed ones
					if status in ['queued', 'running', 'completed', 'failed']:
						# Check if job is recent (within last 24 hours)
						created_at = job_data.get('created_at')
						if created_at:
							from frappe.utils import get_datetime, now_datetime
							created_datetime = get_datetime(created_at)
							age_hours = (now_datetime() - created_datetime).total_seconds() / 3600

							# Only show jobs from last 24 hours
							if age_hours <= 24:
								active_jobs.append({
									'job_id': job_id,
									'status': status,
									'progress': job_data.get('progress'),
									'created_at': created_at,
									'doctypes': job_data.get('doctypes', []),
									'export_format': job_data.get('export_format'),
									'total_doctypes': job_data.get('total_doctypes'),
									'total_records': job_data.get('total_records'),
									'error': job_data.get('error')
								})
			except Exception as e:
				logger.error(f"Error processing backup job record: {str(e)}")
				continue

		# Sort by created_at descending (most recent first)
		active_jobs.sort(key=lambda x: x.get('created_at', ''), reverse=True)

		logger.info(f"Found {len(active_jobs)} active backup jobs for user {current_user}")
		return active_jobs

	except Exception as e:
		logger.error(f"Error getting active backup jobs: {str(e)}")
		return []


@frappe.whitelist()
def download_backup(job_id):
	"""Download a completed backup file

	Args:
		job_id: Unique job identifier

	Returns:
		dict: File URL for download or file data for small files
	"""
	try:
		logger.info(f"Download request for job {job_id}")

		# Try cache first, then database (for persistence after page refresh)
		job_data = frappe.cache().get_value(f'backup_job_{job_id}')

		if job_data:
			job_info = json.loads(job_data)
		else:
			# Get from database if cache expired
			job_info = get_backup_job_from_db(job_id)
			if not job_info:
				logger.error(f"Job {job_id} not found in cache or database")
				frappe.throw(_("Job not found or expired"))

		logger.info(f"Job {job_id} status: {job_info.get('status')}")

		if job_info.get('status') != 'completed':
			status = job_info.get('status', 'unknown')
			logger.error(f"Job {job_id} status is {status}, not completed")
			frappe.throw(_("Backup is not completed yet. Status: {0}").format(status))

		file_path = job_info.get('file_path')
		if not file_path:
			logger.error(f"Job {job_id} has no file_path")
			frappe.throw(_("Backup file path not found"))

		logger.info(f"Job {job_id} file path: {file_path}")

		if not os.path.exists(file_path):
			logger.error(f"Job {job_id} file does not exist at {file_path}")
			frappe.throw(_("Backup file not found at expected location"))

		# Get file size
		file_size = os.path.getsize(file_path)
		logger.info(f"Job {job_id} file size: {file_size} bytes ({file_size / 1024 / 1024:.2f} MB)")

		# For large files (>5MB), use direct file serving instead of base64
		# Reduced from 10MB to avoid base64 encoding overhead on medium-sized files
		if file_size > 5 * 1024 * 1024:  # 5 MB
			logger.info(f"Large file detected (>{file_size / 1024 / 1024:.1f}MB), using direct download method")

			# Keep file in original location, don't move it (for persistence)
			filename = job_info.get('filename')

			# Return download URL with job_id
			return {
				'success': True,
				'use_url': True,
				'download_url': f'/api/method/data_tools.data_tools.page.partial_backup.partial_backup.serve_backup_file?job_id={job_id}',
				'filename': filename,
				'total_doctypes': job_info.get('total_doctypes'),
				'total_records': job_info.get('total_records'),
				'total_files': job_info.get('total_files', 0),
				'file_size': file_size
			}
		else:
			# For small files, use the old method (base64 encoding)
			logger.info(f"Small file, using base64 encoding")
			with open(file_path, 'rb') as f:
				file_content = f.read()

			file_data = base64.b64encode(file_content).decode()
			logger.info(f"Job {job_id} file read successfully, size: {len(file_content)} bytes")

			# Keep the file for future downloads (don't delete)

			return {
				'success': True,
				'use_url': False,
				'file_data': file_data,
				'filename': job_info.get('filename'),
				'total_doctypes': job_info.get('total_doctypes'),
				'total_records': job_info.get('total_records'),
				'total_files': job_info.get('total_files', 0),
				'file_size': file_size
			}

	except Exception as e:
		logger.error(f"Error downloading backup {job_id}: {str(e)}")
		safe_log_error(f"Download failed: {str(e)}", f"Backup Download Error")
		raise


@frappe.whitelist()
def serve_backup_file(job_id):
	"""Serve a backup file for download using job_id with support for large files

	This function uses nginx X-Accel-Redirect for efficient file serving when available,
	falling back to chunked streaming for compatibility.

	Args:
		job_id: Job identifier to locate the backup file
	"""
	try:
		logger.info(f"serve_backup_file called for job_id: {job_id}")

		# Get job info from cache or database
		job_data = frappe.cache().get_value(f'backup_job_{job_id}')

		if job_data:
			job_info = json.loads(job_data)
			logger.info(f"Found job in cache")
		else:
			logger.info(f"Job not in cache, checking database")
			job_info = get_backup_job_from_db(job_id)
			if not job_info:
				logger.error(f"Job {job_id} not found in database")
				frappe.throw(_("Backup job not found"))

		file_path = job_info.get('file_path')
		filename = job_info.get('filename')

		logger.info(f"File path: {file_path}, Filename: {filename}")

		if not file_path or not os.path.exists(file_path):
			logger.error(f"File not found at path: {file_path}")
			frappe.throw(_("Backup file not found"))

		file_size = os.path.getsize(file_path)
		logger.info(f"Serving backup file: {filename} for job {job_id}, size: {file_size / 1024 / 1024:.2f} MB")

		# Use nginx X-Accel-Redirect for efficient large file serving
		# This offloads file serving to nginx, which is much faster than Python
		if file_size > 5 * 1024 * 1024:  # 5 MB threshold
			try:
				# Get the site path
				site_path = frappe.get_site_path()

				# Calculate relative path from site directory
				if file_path.startswith(site_path):
					# Path is within site directory - use X-Accel-Redirect
					relative_path = file_path[len(site_path):]

					# Set nginx X-Accel-Redirect header
					frappe.local.response['type'] = 'binary'
					frappe.local.response['filename'] = filename

					# Use X-Accel-Redirect to let nginx serve the file
					# Nginx will handle this much faster than Python
					# Note: Use frappe.response.headers instead of importing frappe.utils locally
					# (importing frappe.utils here shadows the global frappe module)
					frappe.local.response.headers = {
						'X-Accel-Redirect': f'/protected{relative_path}',
						'Content-Type': 'application/octet-stream',
						'Content-Disposition': f'attachment; filename="{filename}"'
					}

					logger.info(f"Using X-Accel-Redirect for large file: {filename}")
					return
			except Exception as nginx_err:
				logger.warning(f"X-Accel-Redirect failed, falling back to streaming: {str(nginx_err)}")

		# Fallback: Use chunked reading for memory efficiency
		# Read file in chunks to avoid loading entire file into memory
		logger.info(f"Using chunked streaming for file: {filename}")

		CHUNK_SIZE = 1024 * 1024  # 1 MB chunks

		# For chunked reading, we need to read the entire file but in chunks
		# This is more memory-efficient than f.read() for large files
		file_chunks = []
		with open(file_path, 'rb') as f:
			while True:
				chunk = f.read(CHUNK_SIZE)
				if not chunk:
					break
				file_chunks.append(chunk)

		file_content = b''.join(file_chunks)

		frappe.local.response.filename = filename
		frappe.local.response.filecontent = file_content
		frappe.local.response.type = "download"

		logger.info(f"File {filename} loaded into response successfully, size: {len(file_content)} bytes")

	except Exception as e:
		logger.error(f"Error serving backup file for job {job_id}: {str(e)}")
		import traceback
		logger.error(traceback.format_exc())
		frappe.throw(_("Error downloading file: {0}").format(str(e)))


def apply_table_transformation(table_name, table_transformations):
	"""Apply table name transformation if matching rule exists

	Args:
		table_name: Original table name (e.g., "tabCompeny")
		table_transformations: List of transformation rules
			Format: [{"old_table_name": "tabCompeny", "new_table_name": "tabCompany"}]

	Returns:
		str: Transformed table name or original if no match
	"""
	if not table_transformations:
		return table_name

	for transform in table_transformations:
		old_name = transform.get('old_table_name')
		new_name = transform.get('new_table_name')

		if old_name and new_name and table_name == old_name:
			logger.info(f"Transforming table name: '{old_name}' → '{new_name}'")
			return new_name

	return table_name


def apply_field_transformations(records, doctype_name, transformations):
	"""Apply field value transformations to records

	Args:
		records: List of record dictionaries
		doctype_name: Name of the DocType being processed
		transformations: List of transformation rules
			Format: [
				{
					"doctype": "Employee",
					"field": "company",
					"old_value": "Test",
					"new_value": "caratred"
				}
			]

	Returns:
		list: Records with transformations applied
	"""
	if not transformations or not records:
		return records

	# Filter transformations for this doctype
	doctype_transformations = [
		t for t in transformations
		if t.get('doctype', '').lower() == doctype_name.lower()
	]

	if not doctype_transformations:
		return records

	logger.info(f"Applying {len(doctype_transformations)} transformation(s) to {doctype_name}")
	logger.info(f"Transformations: {doctype_transformations}")
	logger.info(f"Number of records: {len(records)}")

	# Log first record's keys for debugging
	if records:
		logger.info(f"Sample record keys: {list(records[0].keys())}")

	# Apply transformations to each record
	for record in records:
		for transform in doctype_transformations:
			field_name = transform.get('field')
			old_value = transform.get('old_value')
			new_value = transform.get('new_value')

			if not field_name:
				continue

			# Find the actual field name (case-insensitive match)
			actual_field_name = None
			for key in record.keys():
				if key.lower() == field_name.lower():
					actual_field_name = key
					break

			# Check if field exists in record
			if actual_field_name:
				current_value = record[actual_field_name]

				# Apply transformation if value matches
				# Treat None or empty string as "replace all values"
				should_replace = (
					old_value is None or
					old_value == '' or
					str(current_value) == str(old_value)
				)

				if should_replace:
					record[actual_field_name] = new_value
					logger.info(f"Transformed {doctype_name}.{actual_field_name}: '{current_value}' → '{new_value}'")
			else:
				logger.warning(f"Field '{field_name}' not found in {doctype_name} record. Available fields: {list(record.keys())}")

	return records


def create_json_backup(doctypes, include_files=False, job_id=None, field_transformations=None, table_transformations=None):
	"""Create JSON backup of selected DocTypes

	Args:
		doctypes: List of DocType names to backup
		include_files: Boolean to include file attachments
		job_id: Optional job ID for progress tracking
		field_transformations: Optional list of field transformation rules
		table_transformations: Optional list of table name transformation rules
	"""
	backup_data = {
		"backup_info": {
			"created_by": frappe.session.user,
			"creation_date": frappe.utils.now(),
			"frappe_version": frappe.__version__,
			"total_doctypes": len(doctypes),
			"include_files": include_files
		},
		"doctypes": []
	}

	total_records = 0
	total_files = 0
	file_paths = []  # Track files to include in backup

	for idx, doctype_name in enumerate(doctypes):
		try:
			# Get table size information
			table_info = get_table_size(doctype_name)

			# Update progress and status if job_id is provided
			if job_id:
				update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - Size: {table_info['size_mb']}MB, Rows: {table_info['row_count']}")
				update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], 0)

			# Get DocType definition
			doctype_doc = frappe.get_doc("DocType", doctype_name)
			doctype_json = doctype_doc.as_dict()

			# Get all records for this DocType
			records = []
			if doctype_doc.issingle:
				# Single DocType - get the single document
				if frappe.db.exists(doctype_name, doctype_name):
					doc = frappe.get_doc(doctype_name, doctype_name)
					records.append(doc.as_dict())
			else:
				# Regular DocType - get all documents efficiently in batches
				# Use bulk fetching to reduce database round trips
				batch_size = 500  # Fetch 500 records at a time
				doc_names = frappe.get_all(doctype_name, pluck='name')

				# Process in batches to optimize memory and speed
				for i in range(0, len(doc_names), batch_size):
					batch_names = doc_names[i:i + batch_size]
					for name in batch_names:
						try:
							doc = frappe.get_doc(doctype_name, name)
							records.append(doc.as_dict())
						except Exception as e:
							safe_log_error(f"Error fetching {doctype_name} - {name}: {str(e)}")

					# Update progress and status for large doctypes
					if job_id and len(doc_names) > batch_size:
						progress_pct = ((i + len(batch_names)) / len(doc_names)) * 100
						current_record_count = i + len(batch_names)
						update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - {progress_pct:.1f}% ({current_record_count}/{len(doc_names)} records)...")
						# Update doctype status with intermediate record count
						update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], current_record_count)

			# Apply field transformations if specified
			if field_transformations:
				records = apply_field_transformations(records, doctype_name, field_transformations)

			# Collect file attachments if requested
			doctype_files = []
			if include_files:
				doctype_files = get_doctype_files(doctype_name, records)
				file_paths.extend(doctype_files)
				total_files += len(doctype_files)

			backup_data["doctypes"].append({
				"doctype": doctype_name,
				"definition": doctype_json,
				"records": records,
				"record_count": len(records),
				"file_count": len(doctype_files) if include_files else 0
			})

			total_records += len(records)

			# Mark doctype as completed
			if job_id:
				update_doctype_status(job_id, doctype_name, 'completed', table_info['size_mb'], len(records))

		except Exception as e:
			error_msg = str(e)
			safe_log_error(f"Error backing up {doctype_name}: {error_msg}", "JSON Backup Error")

			# Mark doctype as failed
			if job_id:
				update_doctype_status(job_id, doctype_name, 'failed', 0, 0, error_msg)

			# Continue with other doctypes

	backup_data["backup_info"]["total_records"] = total_records
	backup_data["backup_info"]["total_files"] = total_files

	# Ensure all doctypes in the backup are marked as completed
	if job_id:
		finalize_backup_status(job_id, doctypes, backup_data["doctypes"])

	# Update progress
	if job_id:
		update_job_progress(job_id, "Creating backup archive...")

	# Create ZIP file
	zip_buffer = BytesIO()
	with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
		# Add JSON data to ZIP
		json_data = json.dumps(backup_data, indent=2, default=str)
		zip_file.writestr('backup_data.json', json_data)

		# Add metadata file
		metadata = {
			"doctypes": [dt["doctype"] for dt in backup_data["doctypes"]],
			"total_records": total_records,
			"total_files": total_files,
			"include_files": include_files,
			"created_by": frappe.session.user,
			"creation_date": frappe.utils.now()
		}
		zip_file.writestr('metadata.json', json.dumps(metadata, indent=2, default=str))

		# Add files to ZIP
		if include_files and file_paths:
			if job_id:
				update_job_progress(job_id, f"Adding {len(file_paths)} files to backup...")

			files_added = 0
			files_failed = 0

			for file_info in file_paths:
				try:
					# Handle both absolute and relative paths
					file_url = file_info['file_path']

					# Get the actual file path on disk
					if file_url.startswith('/files/'):
						# Public file
						file_path = frappe.get_site_path('public', 'files', file_url.replace('/files/', ''))
					elif file_url.startswith('/private/files/'):
						# Private file
						file_path = frappe.get_site_path('private', 'files', file_url.replace('/private/files/', ''))
					else:
						# Try direct path
						file_path = frappe.get_site_path() + file_url

					if os.path.exists(file_path):
						# Add file with relative path in zip
						arcname = f"files{file_url}"
						zip_file.write(file_path, arcname)
						files_added += 1
						logger.debug(f"Added file: {file_url}")
					else:
						logger.warning(f"File not found: {file_path}")
						files_failed += 1
				except Exception as e:
					logger.error(f"Error adding file {file_info.get('file_path')}: {str(e)}")
					files_failed += 1

			logger.info(f"Files added: {files_added}, failed: {files_failed}")

	# Encode to base64 for download
	zip_buffer.seek(0)
	file_data = base64.b64encode(zip_buffer.getvalue()).decode()

	return {
		"success": True,
		"file_data": file_data,
		"filename": f"partial_backup_{frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')}.zip",
		"total_doctypes": len(backup_data["doctypes"]),
		"total_records": total_records,
		"total_files": total_files
	}


def create_csv_backup(doctypes, include_files=False, job_id=None, field_transformations=None):
	"""Create CSV backup of selected DocTypes (records only)

	Args:
		doctypes: List of DocType names to backup
		include_files: Boolean to include file attachments
		job_id: Optional job ID for progress tracking
		field_transformations: Optional list of field transformation rules
	"""
	total_records = 0
	total_files = 0
	file_paths = []
	doctype_record_counts = {}  # Track record count per doctype for status finalization

	# Create ZIP file to hold multiple CSV files
	zip_buffer = BytesIO()
	with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
		for idx, doctype_name in enumerate(doctypes):
			try:
				# Get table size information
				table_info = get_table_size(doctype_name)

				# Update progress and status if job_id is provided
				if job_id:
					update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - Size: {table_info['size_mb']}MB, Rows: {table_info['row_count']}")
					update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], 0)

				# Get DocType definition
				doctype_doc = frappe.get_doc("DocType", doctype_name)

				# Get all records for this DocType
				records = []
				if doctype_doc.issingle:
					# Single DocType - get the single document
					if frappe.db.exists(doctype_name, doctype_name):
						doc = frappe.get_doc(doctype_name, doctype_name)
						records.append(doc.as_dict())
				else:
					# Regular DocType - get all documents efficiently in batches
					batch_size = 500  # Fetch 500 records at a time
					doc_names = frappe.get_all(doctype_name, pluck='name')

					# Process in batches to optimize memory and speed
					for i in range(0, len(doc_names), batch_size):
						batch_names = doc_names[i:i + batch_size]
						for name in batch_names:
							try:
								doc = frappe.get_doc(doctype_name, name)
								records.append(doc.as_dict())
							except Exception as e:
								safe_log_error(f"Error fetching {doctype_name} - {name}: {str(e)}")

						# Update progress and status for large doctypes
						if job_id and len(doc_names) > batch_size:
							progress_pct = ((i + len(batch_names)) / len(doc_names)) * 100
							current_record_count = i + len(batch_names)
							update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - {progress_pct:.1f}% ({current_record_count}/{len(doc_names)} records)...")
							# Update doctype status with intermediate record count
							update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], current_record_count)

				# Apply field transformations if specified
				if field_transformations:
					records = apply_field_transformations(records, doctype_name, field_transformations)

				# Generate CSV for this DocType
				if records:
					csv_buffer = StringIO()

					# Get all field names from first record
					fieldnames = list(records[0].keys())

					# Create CSV writer
					writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
					writer.writeheader()

					# Write all records
					for record in records:
						# Convert None values to empty strings and handle complex types
						clean_record = {}
						for key, value in record.items():
							if value is None:
								clean_record[key] = ''
							elif isinstance(value, (dict, list)):
								clean_record[key] = json.dumps(value)
							else:
								clean_record[key] = str(value)
						writer.writerow(clean_record)

					# Add CSV file to ZIP
					csv_content = csv_buffer.getvalue()
					zip_file.writestr(f"{doctype_name}.csv", csv_content)

					total_records += len(records)
					logger.info(f"Added {len(records)} records for {doctype_name} to CSV backup")

				# Collect file attachments if requested
				if include_files and records:
					doctype_files = get_doctype_files(doctype_name, records)
					file_paths.extend(doctype_files)
					total_files += len(doctype_files)

				# Track record count for this doctype
				record_count = len(records) if records else 0
				doctype_record_counts[doctype_name] = record_count

				# Mark doctype as completed
				if job_id:
					update_doctype_status(job_id, doctype_name, 'completed', table_info['size_mb'], record_count)

			except Exception as e:
				error_msg = f"Error backing up {doctype_name}: {str(e)}"
				safe_log_error(error_msg, "CSV Backup Error")
				logger.error(error_msg)

				# Mark doctype as failed
				if job_id:
					update_doctype_status(job_id, doctype_name, 'failed', 0, 0, error_msg)

		# Add metadata file
		metadata = {
			"export_format": "csv",
			"doctypes": doctypes,
			"total_records": total_records,
			"total_files": total_files,
			"include_files": include_files,
			"created_by": frappe.session.user,
			"creation_date": frappe.utils.now()
		}
		zip_file.writestr('metadata.json', json.dumps(metadata, indent=2, default=str))

		# Add files to ZIP if requested
		if include_files and file_paths:
			if job_id:
				update_job_progress(job_id, f"Adding {len(file_paths)} files to backup...")

			files_added = 0
			files_failed = 0

			for file_info in file_paths:
				try:
					file_url = file_info['file_path']

					# Get the actual file path on disk
					if file_url.startswith('/files/'):
						file_path = frappe.get_site_path('public', 'files', file_url.replace('/files/', ''))
					elif file_url.startswith('/private/files/'):
						file_path = frappe.get_site_path('private', 'files', file_url.replace('/private/files/', ''))
					else:
						file_path = frappe.get_site_path() + file_url

					if os.path.exists(file_path):
						arcname = f"files{file_url}"
						zip_file.write(file_path, arcname)
						files_added += 1
					else:
						logger.warning(f"File not found: {file_path}")
						files_failed += 1
				except Exception as e:
					logger.error(f"Error adding file {file_info.get('file_path')}: {str(e)}")
					files_failed += 1

			logger.info(f"CSV backup - Files added: {files_added}, failed: {files_failed}")

	# Finalize status for all successfully processed doctypes
	if job_id:
		finalize_sql_backup_status(job_id, doctypes, doctype_record_counts)

	# Encode to base64 for download
	zip_buffer.seek(0)
	file_data = base64.b64encode(zip_buffer.getvalue()).decode()

	return {
		"success": True,
		"file_data": file_data,
		"filename": f"partial_backup_csv_{frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')}.zip",
		"total_doctypes": len(doctypes),
		"total_records": total_records,
		"total_files": total_files
	}


def create_sql_backup_fast(doctypes, include_files=False, job_id=None, field_transformations=None, table_transformations=None):
	"""Create SQL backup using Frappe's BackupGenerator with transformation support

	This is a hybrid approach that leverages Frappe's optimized mysqldump-based backup
	for speed, then applies field and table transformations as post-processing.

	Benefits:
	- Uses native mysqldump (10-100x faster than Python row-by-row export)
	- Preserves all transformation features
	- No memory issues or database crashes
	- Handles large datasets efficiently

	Args:
		doctypes: List of DocType names to backup
		include_files: Boolean to include file attachments
		job_id: Optional job ID for progress tracking
		field_transformations: Optional list of field transformation rules
		table_transformations: Optional list of table name transformation rules

	Returns:
		dict: Backup information including file path and statistics
	"""
	from frappe.utils.backups import BackupGenerator
	import gzip

	try:
		logger.info(f"Starting FAST SQL backup for {len(doctypes)} doctypes using Frappe BackupGenerator")

		# Update initial status
		if job_id:
			update_job_progress(job_id, f"Initializing fast backup using Frappe BackupGenerator...")

		# Get database credentials from site_config
		site_config = frappe.get_site_config()
		db_name = site_config.get('db_name')
		db_user = frappe.conf.db_user or site_config.get('db_user')
		db_password = frappe.conf.db_password or site_config.get('db_password')
		db_host = site_config.get('db_host', '127.0.0.1')
		db_port = site_config.get('db_port', 3306)

		# Create backup path - use temporary directory for intermediate files
		temp_backup_dir = frappe.get_site_path('private', 'backups')
		os.makedirs(temp_backup_dir, exist_ok=True)
		timestamp = frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')

		# Step 1: Use Frappe's BackupGenerator for fast mysqldump
		logger.info("Step 1: Creating base backup using mysqldump...")
		if job_id:
			update_job_progress(job_id, f"Step 1/3: Running mysqldump on {len(doctypes)} tables (fast)...")

		# Convert doctype names to comma-separated string for BackupGenerator
		include_doctypes_str = ','.join(doctypes)

		# Initialize Frappe's BackupGenerator with our selected doctypes
		backup_gen = BackupGenerator(
			db_name=db_name,
			user=db_user,
			password=db_password,
			db_host=db_host,
			db_port=db_port,
			db_type='mariadb',
			backup_path=temp_backup_dir,
			include_doctypes=include_doctypes_str,
			verbose=True
		)

		# Set custom backup file name
		backup_gen.set_backup_file_name()
		base_sql_gz_path = backup_gen.backup_path_db

		# Mark all doctypes as processing before dump
		if job_id:
			for doctype in doctypes:
				try:
					table_info = get_table_size(doctype)
					update_doctype_status(job_id, doctype, 'processing', table_info['size_mb'], table_info['row_count'])
				except:
					update_doctype_status(job_id, doctype, 'processing', 0, 0)

		# Take the dump using mysqldump (very fast!)
		backup_gen.take_dump()

		logger.info(f"Base backup created at: {base_sql_gz_path}")

		# Mark all doctypes as completed after successful dump
		if job_id:
			for doctype in doctypes:
				try:
					table_info = get_table_size(doctype)
					update_doctype_status(job_id, doctype, 'completed', table_info['size_mb'], table_info['row_count'])
				except:
					update_doctype_status(job_id, doctype, 'completed', 0, 0)

		# Step 2: Apply transformations if specified
		has_transformations = (field_transformations and len(field_transformations) > 0) or \
		                      (table_transformations and len(table_transformations) > 0)

		if has_transformations:
			logger.info("Step 2: Applying transformations to SQL backup...")
			if job_id:
				update_job_progress(job_id, f"Step 2/3: Applying transformations...")

			# Read the gzipped SQL file, apply transformations, write to new file
			transformed_sql_path = os.path.join(temp_backup_dir, f'partial_backup_{timestamp}_transformed.sql.gz')

			with gzip.open(base_sql_gz_path, 'rt', encoding='utf-8') as f_in:
				with gzip.open(transformed_sql_path, 'wt', encoding='utf-8') as f_out:
					line_count = 0

					for line in f_in:
						transformed_line = line

						# Apply table name transformations
						if table_transformations:
							for transform in table_transformations:
								old_table = transform.get('old_table_name')
								new_table = transform.get('new_table_name')
								if old_table and new_table:
									# Replace table names in various SQL statements
									transformed_line = transformed_line.replace(f'`{old_table}`', f'`{new_table}`')
									transformed_line = transformed_line.replace(f'TABLE `{old_table}`', f'TABLE `{new_table}`')
									transformed_line = transformed_line.replace(f'INTO `{old_table}`', f'INTO `{new_table}`')

						# Apply field value transformations
						# For INSERT statements, we need to parse and transform values
						if field_transformations and transformed_line.strip().startswith('INSERT INTO'):
							for transform in field_transformations:
								doctype = transform.get('doctype')
								field = transform.get('field')
								old_value = transform.get('old_value')
								new_value = transform.get('new_value')

								if doctype and field and new_value is not None:
									# Construct table name
									table_name = f'tab{doctype}'

									# Only transform if this INSERT is for the relevant table
									if f'`{table_name}`' in transformed_line or f'`tab{doctype}`' in transformed_line:
										# Simple string replacement for values
										# Note: This is a basic approach; complex transformations may need SQL parsing
										if old_value:
											# Replace specific old value with new value
											transformed_line = transformed_line.replace(f"'{old_value}'", f"'{new_value}'")
										else:
											# More complex: would need to parse INSERT statement to replace field value
											# For now, log a warning
											logger.warning(f"Field transformation without old_value requires SQL parsing: {doctype}.{field}")

						f_out.write(transformed_line)
						line_count += 1

						# Progress update every 10000 lines
						if line_count % 10000 == 0 and job_id:
							update_job_progress(job_id, f"Step 2/3: Processed {line_count} SQL statements...")

			logger.info(f"Transformed backup created: {transformed_sql_path}")
			final_sql_path = transformed_sql_path

			# Optionally remove the original backup
			try:
				os.remove(base_sql_gz_path)
			except:
				pass
		else:
			logger.info("Step 2: No transformations specified, using original backup")
			final_sql_path = base_sql_gz_path

		# Step 3: Move to final location and finalize
		if job_id:
			update_job_progress(job_id, f"Step 3/3: Finalizing backup...")

		# Move file to partial_backups directory (expected by execute_backup_job)
		final_backup_dir = frappe.get_site_path('private', 'files', 'partial_backups')
		os.makedirs(final_backup_dir, exist_ok=True)

		# Rename to match our naming convention: partial_backup_{timestamp}.sql.gz
		# (BackupGenerator uses different naming: {timestamp}-{site}-partial-database.sql.gz)
		base_name_without_ext = f"partial_backup_{timestamp}"
		renamed_filename = f"{base_name_without_ext}.sql.gz"

		# Build full path WITH job_id prefix (matches old method naming at line 517)
		if job_id:
			final_destination = os.path.join(final_backup_dir, f"{job_id}_{renamed_filename}")
		else:
			final_destination = os.path.join(final_backup_dir, renamed_filename)

		# Move and rename the file to the final location
		import shutil
		shutil.move(final_sql_path, final_destination)

		logger.info(f"Moved backup to final location: {final_destination}")

		# Get file size and stats
		file_size = os.path.getsize(final_destination)
		file_size_mb = file_size / (1024 * 1024)

		# Count total records from doctypes
		total_records = 0
		for doctype in doctypes:
			try:
				count = frappe.db.count(doctype)
				total_records += count
			except:
				pass

		logger.info(f"Fast SQL backup completed: {file_size_mb:.2f} MB, {total_records} total records")

		return {
			"file_path": final_destination,  # Full path including job_id prefix
			"filename": renamed_filename,     # Filename WITHOUT job_id prefix (matches old method)
			"total_doctypes": len(doctypes),
			"total_records": total_records,
			"file_size_mb": file_size_mb,
			"total_files": 0  # File handling can be added separately
		}

	except Exception as e:
		logger.error(f"Error in fast SQL backup: {str(e)}")
		import traceback
		logger.error(traceback.format_exc())
		raise


def create_sql_backup(doctypes, include_files=False, job_id=None, field_transformations=None, table_transformations=None):
	"""Create SQL backup of selected DocTypes with transformations support

	This version uses file-based streaming to prevent database crashes and memory issues
	while still supporting field and table transformations.

	Args:
		doctypes: List of DocType names to backup
		include_files: Boolean to include file attachments
		job_id: Optional job ID for progress tracking
		field_transformations: Optional list of field transformation rules
		table_transformations: Optional list of table name transformation rules
	"""
	total_records = 0
	total_files = 0
	file_paths = []
	doctype_record_counts = {}
	temp_sql_file = None

	try:
		# Create temporary file for SQL content to avoid memory issues
		temp_sql_file = tempfile.NamedTemporaryFile(mode='w', suffix='.sql', delete=False, encoding='utf-8')

		# Write header comment
		temp_sql_file.write(f"""-- Partial Backup SQL Export
-- Created by: {frappe.session.user}
-- Creation date: {frappe.utils.now()}
-- Frappe version: {frappe.__version__}
-- Total DocTypes: {len(doctypes)}
-- Include Files: {include_files}
--
-- This file contains SQL statements to backup selected DocTypes
-- WARNING: This will DROP and recreate tables!
--

SET FOREIGN_KEY_CHECKS=0;
SET SQL_MODE='NO_AUTO_VALUE_ON_ZERO';

""")

		# Process each doctype with memory-efficient streaming
		for idx, doctype_name in enumerate(doctypes):
			try:
				# Get table size information
				table_info = get_table_size(doctype_name)

				# Update progress and status
				if job_id:
					update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - Size: {table_info['size_mb']}MB, Rows: {table_info['row_count']}")
					update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], 0)

				# Get DocType definition
				doctype_doc = frappe.get_doc("DocType", doctype_name)
				table_name = f"tab{doctype_name}"

				# Apply table name transformation if specified
				transformed_table_name = apply_table_transformation(table_name, table_transformations)

				temp_sql_file.write(f"\n-- ==========================================\n")
				temp_sql_file.write(f"-- DocType: {doctype_name}\n")
				temp_sql_file.write(f"-- Module: {doctype_doc.module}\n")
				if doctype_doc.issingle:
					temp_sql_file.write(f"-- Type: Single DocType (stored in tabSingles)\n")
				if transformed_table_name != table_name:
					temp_sql_file.write(f"-- Table Name Transformation: {table_name} → {transformed_table_name}\n")
				temp_sql_file.write(f"-- ==========================================\n\n")

				# Get table structure (skip for Single DocTypes as they don't have their own tables)
				if not doctype_doc.issingle:
					try:
						create_table_sql = frappe.db.sql(f"SHOW CREATE TABLE `{table_name}`", as_dict=True)
						if create_table_sql:
							temp_sql_file.write(f"DROP TABLE IF EXISTS `{transformed_table_name}`;\n")
							# Replace table name in CREATE TABLE statement
							create_stmt = create_table_sql[0]['Create Table']
							create_stmt = create_stmt.replace(f"`{table_name}`", f"`{transformed_table_name}`", 1)
							temp_sql_file.write(create_stmt + ";\n\n")
					except Exception as table_err:
						logger.error(f"Error getting table structure for {doctype_name}: {str(table_err)}")
						temp_sql_file.write(f"-- WARNING: Could not get table structure for {table_name}\n\n")
				else:
					# For Single DocTypes, export data from tabSingles
					temp_sql_file.write(f"-- Single DocType data is stored in tabSingles table\n")
					temp_sql_file.write(f"-- Exporting field values for restoration\n\n")

				# Process records in batches with streaming to file
				records_count = 0
				all_records = []  # Only for file collection if needed

				if doctype_doc.issingle:
					# Single DocType - export from tabSingles table
					if frappe.db.exists(doctype_name, doctype_name):
						try:
							# Get data from tabSingles table
							singles_data = frappe.db.sql("""
								SELECT field, value
								FROM `tabSingles`
								WHERE doctype = %s
								ORDER BY field
							""", (doctype_name,), as_dict=True)

							if singles_data:
								# Delete existing entries first
								temp_sql_file.write(f"DELETE FROM `tabSingles` WHERE doctype = '{doctype_name}';\n\n")

								# Apply field transformations if specified
								if field_transformations:
									# Create a record-like structure for transformations
									record_dict = {row['field']: row['value'] for row in singles_data}
									records_for_transform = [record_dict]
									transformed_records = apply_field_transformations(records_for_transform, doctype_name, field_transformations)

									if transformed_records:
										# Rebuild singles_data from transformed record
										transformed_dict = transformed_records[0]
										singles_data = [
											{'field': k, 'value': v}
											for k, v in transformed_dict.items()
										]

								# Write INSERT statements for tabSingles
								for row in singles_data:
									field_name = str(row['field']).replace("'", "\\'")
									value = str(row['value']).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r") if row['value'] else ''
									temp_sql_file.write(f"INSERT INTO `tabSingles` (doctype, field, value) VALUES ('{doctype_name}', '{field_name}', '{value}');\n")

								temp_sql_file.write("\n")
								records_count = len(singles_data)

								# For file collection, get the full document
								if include_files:
									doc = frappe.get_doc(doctype_name, doctype_name)
									all_records = [doc.as_dict()]
						except Exception as single_err:
							logger.error(f"Error exporting Single DocType {doctype_name}: {str(single_err)}")
							temp_sql_file.write(f"-- ERROR: Could not export Single DocType data: {str(single_err)}\n\n")
				else:
					# Regular DocType - use smaller batches and stream to file
					batch_size = 1000  # Smaller batch size to reduce memory pressure
					offset = 0

					while True:
						# Commit any pending transactions to free up connections
						frappe.db.commit()

						# Fetch batch using direct SQL for better performance
						batch_records = frappe.db.get_all(
							doctype_name,
							fields=['*'],
							as_list=False,
							limit_start=offset,
							limit_page_length=batch_size
						)

						if not batch_records:
							break

						# Apply field transformations
						if field_transformations:
							batch_records = apply_field_transformations(batch_records, doctype_name, field_transformations)

						records_count += len(batch_records)

						# Write INSERT statements directly to file (no memory accumulation)
						write_insert_statements_to_file(temp_sql_file, transformed_table_name, batch_records)

						# Collect records for file attachments if needed
						if include_files:
							all_records.extend(batch_records)

						# Update progress and status with current record count
						if job_id and records_count % (batch_size * 5) == 0:
							update_job_progress(job_id, f"Processing {doctype_name} ({idx+1}/{len(doctypes)}) - {records_count} records exported...")
							# Update doctype status with intermediate record count
							update_doctype_status(job_id, doctype_name, 'processing', table_info['size_mb'], records_count)

						offset += batch_size

						# Break if we got fewer records than batch_size
						if len(batch_records) < batch_size:
							break

						# Clear batch from memory
						del batch_records

				# Collect file attachments if requested
				if include_files and records_count > 0:
					doctype_files = get_doctype_files(doctype_name, all_records if all_records else [])
					file_paths.extend(doctype_files)
					total_files += len(doctype_files)

					# Clear records from memory
					del all_records
					all_records = []

				total_records += records_count
				temp_sql_file.write(f"-- Records exported: {records_count}\n\n")

				# Track record count
				doctype_record_counts[doctype_name] = records_count

				# Mark doctype as completed
				if job_id:
					update_doctype_status(job_id, doctype_name, 'completed', table_info['size_mb'], records_count)

				# Flush file buffer periodically
				temp_sql_file.flush()

			except Exception as e:
				error_msg = f"Error backing up {doctype_name}: {str(e)}"
				safe_log_error(error_msg, "SQL Backup Error")
				temp_sql_file.write(f"-- ERROR: {error_msg}\n\n")

				# Mark doctype as failed
				if job_id:
					update_doctype_status(job_id, doctype_name, 'failed', 0, 0, error_msg)

		# Write footer
		temp_sql_file.write(f"\nSET FOREIGN_KEY_CHECKS=1;\n")
		temp_sql_file.write(f"\n-- Total records exported: {total_records}\n")
		temp_sql_file.write(f"-- Total files: {total_files}\n")
		temp_sql_file.write(f"-- Backup completed: {frappe.utils.now()}\n")

		# Close and read the file
		temp_sql_file.close()

		# Finalize status
		if job_id:
			finalize_sql_backup_status(job_id, doctypes, doctype_record_counts)

		# Read SQL content from file
		with open(temp_sql_file.name, 'r', encoding='utf-8') as f:
			sql_content = f.read()

		# Create final backup file
		if include_files and file_paths:
			if job_id:
				update_job_progress(job_id, f"Creating archive with {len(file_paths)} files...")

			zip_buffer = BytesIO()
			with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zip_file:
				# Add SQL file
				zip_file.writestr('backup.sql', sql_content)

				# Add metadata
				metadata = {
					"backup_type": "partial_sql",
					"created_by": frappe.session.user,
					"creation_date": frappe.utils.now(),
					"frappe_version": frappe.__version__,
					"doctypes": doctypes,
					"total_records": total_records,
					"total_files": total_files,
					"include_files": include_files,
					"has_transformations": bool(field_transformations or table_transformations)
				}
				zip_file.writestr('metadata.json', json.dumps(metadata, indent=2, default=str))

				# Add files
				files_added = 0
				files_failed = 0

				for file_info in file_paths:
					try:
						file_url = file_info['file_path']

						if file_url.startswith('/files/'):
							file_path = frappe.get_site_path('public', 'files', file_url.replace('/files/', ''))
						elif file_url.startswith('/private/files/'):
							file_path = frappe.get_site_path('private', 'files', file_url.replace('/private/files/', ''))
						else:
							file_path = frappe.get_site_path() + file_url

						if os.path.exists(file_path):
							arcname = f"files{file_url}"
							zip_file.write(file_path, arcname)
							files_added += 1
						else:
							logger.warning(f"File not found: {file_path}")
							files_failed += 1
					except Exception as e:
						logger.error(f"Error adding file {file_info.get('file_path')}: {str(e)}")
						files_failed += 1

				logger.info(f"SQL backup - Files added: {files_added}, failed: {files_failed}")

			zip_buffer.seek(0)
			file_data = base64.b64encode(zip_buffer.getvalue()).decode()
			filename = f"partial_backup_{frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')}.zip"
		else:
			# Just SQL file
			file_data = base64.b64encode(sql_content.encode('utf-8')).decode()
			filename = f"partial_backup_{frappe.utils.now_datetime().strftime('%Y%m%d_%H%M%S')}.sql"

		# Clean up temporary file
		try:
			os.unlink(temp_sql_file.name)
		except Exception as e:
			logger.warning(f"Error removing temp file: {str(e)}")

		return {
			"success": True,
			"file_data": file_data,
			"filename": filename,
			"total_doctypes": len(doctypes),
			"total_records": total_records,
			"total_files": total_files
		}

	except Exception as e:
		error_msg = f"Error creating SQL backup: {str(e)}"
		logger.error(error_msg)
		safe_log_error(error_msg, "SQL Backup Error")

		# Clean up temp file
		if temp_sql_file:
			try:
				if hasattr(temp_sql_file, 'name'):
					if not temp_sql_file.closed:
						temp_sql_file.close()
					os.unlink(temp_sql_file.name)
			except:
				pass

		# Mark all doctypes as failed
		if job_id:
			for doctype_name in doctypes:
				update_doctype_status(job_id, doctype_name, 'failed', 0, 0, error_msg)

		raise


def write_insert_statements_to_file(file_handle, table_name, records):
	"""Write INSERT statements directly to file to avoid memory accumulation

	Args:
		file_handle: Open file handle to write to
		table_name: Name of the table
		records: List of record dictionaries
	"""
	if not records:
		return

	# Get column names from first record
	columns = list(records[0].keys())
	column_list = ", ".join([f"`{col}`" for col in columns])

	# Write INSERT statements in smaller batches (50 records per INSERT)
	batch_size = 50
	for i in range(0, len(records), batch_size):
		batch = records[i:i + batch_size]
		values_list = []

		for record in batch:
			values = []
			for col in columns:
				value = record.get(col)
				if value is None:
					values.append("NULL")
				elif isinstance(value, (int, float)):
					values.append(str(value))
				elif isinstance(value, bool):
					values.append("1" if value else "0")
				else:
					# Escape string values properly
					escaped_value = str(value).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")
					values.append(f"'{escaped_value}'")
			values_list.append(f"({', '.join(values)})")

		# Write INSERT statement
		insert_stmt = f"INSERT INTO `{table_name}` ({column_list}) VALUES\n  "
		insert_stmt += ",\n  ".join(values_list) + ";\n\n"
		file_handle.write(insert_stmt)

		# Clear values_list from memory
		del values_list




def get_doctype_files(doctype_name, records):
	"""Get all file attachments for a DocType's records

	Args:
		doctype_name: Name of the DocType
		records: List of record dictionaries

	Returns:
		list: List of file info dictionaries with file_path
	"""
	file_list = []
	seen_files = set()  # Track unique files

	if not records:
		logger.info(f"No records for {doctype_name}")
		return file_list

	# Get all record names
	record_names = [r.get('name') for r in records if r.get('name')]

	if not record_names:
		logger.warning(f"No record names found for {doctype_name}")
		return file_list

	logger.info(f"Getting files for {doctype_name}, {len(record_names)} records")

	try:
		# Method 1: Query File doctype for attachments linked to these records
		files = frappe.get_all(
			'File',
			filters={
				'attached_to_doctype': doctype_name,
				'attached_to_name': ['in', record_names]
			},
			fields=['name', 'file_url', 'file_name', 'attached_to_name']
		)

		logger.info(f"Found {len(files)} files in File doctype for {doctype_name}")

		for file_doc in files:
			if file_doc.file_url:
				# Convert URL to file path
				file_url = file_doc.file_url
				if file_url.startswith('/files/') or file_url.startswith('/private/files/'):
					if file_url not in seen_files:
						file_list.append({
							'file_path': file_url,
							'file_name': file_doc.file_name,
							'attached_to': file_doc.attached_to_name
						})
						seen_files.add(file_url)

		# Method 2: Check for Attach and Attach Image fields in DocType
		doctype_meta = frappe.get_meta(doctype_name)
		attach_fields = []

		for field in doctype_meta.fields:
			if field.fieldtype in ['Attach', 'Attach Image']:
				attach_fields.append(field.fieldname)

		if attach_fields:
			logger.info(f"{doctype_name} has attach fields: {attach_fields}")

			# Check each record for file URLs in attach fields
			for record in records:
				for field_name in attach_fields:
					file_url = record.get(field_name)
					if file_url and isinstance(file_url, str):
						if file_url.startswith('/files/') or file_url.startswith('/private/files/'):
							if file_url not in seen_files:
								file_list.append({
									'file_path': file_url,
									'file_name': os.path.basename(file_url),
									'attached_to': record.get('name'),
									'field': field_name
								})
								seen_files.add(file_url)

	except Exception as e:
		logger.error(f"Error getting files for {doctype_name}: {str(e)}")
		safe_log_error(f"File collection error: {str(e)}", f"Get Files - {doctype_name}")

	logger.info(f"Total files collected for {doctype_name}: {len(file_list)}")
	return file_list


def update_job_progress(job_id, progress_message):
	"""Update the progress message for a job

	Args:
		job_id: Unique job identifier
		progress_message: Progress message to display
	"""
	try:
		job_data = json.loads(frappe.cache().get_value(f'backup_job_{job_id}') or '{}')
		if job_data:
			job_data['progress'] = progress_message
			frappe.cache().set_value(f'backup_job_{job_id}', json.dumps(job_data), expires_in_sec=50400)
	except Exception as e:
		safe_log_error(f"Error updating job progress: {str(e)}")


def get_table_size(doctype_name):
	"""Get the size of a table in MB

	Args:
		doctype_name: Name of the DocType

	Returns:
		dict: Dictionary with table size information
	"""
	try:
		# Check if it's a Single DocType first
		doctype_meta = frappe.get_meta(doctype_name)

		if doctype_meta.issingle:
			# Single DocTypes don't have their own tables - they use tabSingles
			# Count records in tabSingles for this doctype
			row_count = frappe.db.sql("""
				SELECT COUNT(*) as count
				FROM `tabSingles`
				WHERE doctype = %s
			""", (doctype_name,), as_dict=True)

			count = row_count[0]['count'] if row_count else 0

			return {
				'table_name': 'tabSingles',
				'size_mb': 0.01,  # Negligible size for singles
				'row_count': count,
				'is_single': True
			}

		# Regular DocType - get table size
		table_name = f"tab{doctype_name}"
		result = frappe.db.sql(f"""
			SELECT
				table_name,
				ROUND(((data_length + index_length) / 1024 / 1024), 2) AS size_mb,
				table_rows
			FROM information_schema.TABLES
			WHERE table_schema = %s
			AND table_name = %s
		""", (frappe.conf.db_name, table_name), as_dict=True)

		if result:
			return {
				'table_name': result[0]['table_name'],
				'size_mb': result[0]['size_mb'] or 0,
				'row_count': result[0]['table_rows'] or 0,
				'is_single': False
			}
		return {'table_name': table_name, 'size_mb': 0, 'row_count': 0, 'is_single': False}
	except Exception as e:
		safe_log_error(f"Error getting table size for {doctype_name}: {str(e)}")
		return {'table_name': f"tab{doctype_name}", 'size_mb': 0, 'row_count': 0, 'is_single': False}


def _update_site_comp_status(job_id, comp_key, status, size_mb=0, error=None):
	"""Update the status of a site component in the backup status cache."""
	try:
		status_key = f'backup_job_{job_id}_status'
		raw = frappe.cache().get_value(status_key)
		status_data = json.loads(raw) if raw else {'doctypes': []}
		for entry in status_data['doctypes']:
			if entry.get('component_key') == comp_key:
				entry['status'] = status
				if size_mb:
					entry['size_mb'] = round(size_mb, 3)
				entry['updated_at'] = frappe.utils.now()
				if error:
					entry['error'] = str(error)[:300]
				break
		frappe.cache().set_value(status_key, json.dumps(status_data), expires_in_sec=50400)
	except Exception as e:
		logger.error(f"Failed to update site component status {comp_key}: {e}")


def _append_site_components_to_zip(zip_path, site_components, job_id):
	"""Open zip_path in append mode and add selected site components."""
	logger.info(f"Appending site components {site_components} to zip {zip_path}")
	with zipfile.ZipFile(zip_path, 'a', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:

		if 'site_config' in site_components:
			_update_site_comp_status(job_id, 'site_config', 'processing')
			try:
				cfg_path = frappe.get_site_path('site_config.json')
				logger.info(f"site_config path: {cfg_path}, exists: {os.path.exists(cfg_path)}")
				if os.path.exists(cfg_path):
					zf.write(cfg_path, 'site_config/site_config.json')
					size_mb = os.path.getsize(cfg_path) / (1024 * 1024)
					logger.info(f"site_config written to zip, size: {size_mb:.4f} MB")
					_update_site_comp_status(job_id, 'site_config', 'completed', size_mb)
				else:
					_update_site_comp_status(job_id, 'site_config', 'failed', error='site_config.json not found')
			except Exception as e:
				_update_site_comp_status(job_id, 'site_config', 'failed', error=e)
				safe_log_error(f"Site backup site_config failed: {e}", "Site Backup")

		if 'private_files' in site_components:
			_update_site_comp_status(job_id, 'private_files', 'processing')
			try:
				priv_dir = frappe.get_site_path('private', 'files')
				total_size = 0
				file_count = 0
				# Excluded subdirectories: partial_backups (our own backup store), downloads (temp serving dir)
				_SKIP_DIRS = {'partial_backups', 'downloads'}
				if os.path.isdir(priv_dir):
					for root, dirs, files in os.walk(priv_dir):
						dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
						for fname in files:
							fpath = os.path.join(root, fname)
							try:
								arcname = os.path.join('private_files', os.path.relpath(fpath, priv_dir))
								zf.write(fpath, arcname)
								total_size += os.path.getsize(fpath)
								file_count += 1
							except Exception as fe:
								logger.warning(f"Site backup: skipping private file {fpath}: {fe}")
				logger.info(f"Site backup private_files: {file_count} files, {total_size/(1024*1024):.2f} MB")
				_update_site_comp_status(job_id, 'private_files', 'completed', total_size / (1024 * 1024))
			except Exception as e:
				_update_site_comp_status(job_id, 'private_files', 'failed', error=e)
				safe_log_error(f"Site backup private_files failed: {e}", "Site Backup")

		if 'public_files' in site_components:
			_update_site_comp_status(job_id, 'public_files', 'processing')
			try:
				pub_dir = frappe.get_site_path('public', 'files')
				total_size = 0
				file_count = 0
				if os.path.isdir(pub_dir):
					for root, dirs, files in os.walk(pub_dir):
						for fname in files:
							fpath = os.path.join(root, fname)
							try:
								arcname = os.path.join('public_files', os.path.relpath(fpath, pub_dir))
								zf.write(fpath, arcname)
								total_size += os.path.getsize(fpath)
								file_count += 1
							except Exception as fe:
								logger.warning(f"Site backup: skipping public file {fpath}: {fe}")
				logger.info(f"Site backup public_files: {file_count} files, {total_size/(1024*1024):.2f} MB")
				_update_site_comp_status(job_id, 'public_files', 'completed', total_size / (1024 * 1024))
			except Exception as e:
				_update_site_comp_status(job_id, 'public_files', 'failed', error=e)
				safe_log_error(f"Site backup public_files failed: {e}", "Site Backup")

	# Log final zip contents for verification
	try:
		with zipfile.ZipFile(zip_path, "r") as zf_check:
			names = zf_check.namelist()
		logger.info(f"Site components appended. Zip has {len(names)} entries. First 20: {names[:20]}")
	except Exception as log_e:
		logger.warning(f"Could not verify final zip: {log_e}")


_SITE_COMPONENT_META = {
	'site_config':   {'label': 'Site Config',   'icon': 'site_config.json'},
	'private_files': {'label': 'Private Files', 'icon': 'private_files/'},
	'public_files':  {'label': 'Public Files',  'icon': 'public_files/'},
}


def initialize_all_doctype_status(job_id, doctypes, site_components=None):
	"""Initialize status tracking for all doctypes (and optional site components).

	Args:
		job_id: Unique job identifier
		doctypes: List of all DocType names to backup
		site_components: Optional list of site-level component keys
	"""
	try:
		status_key = f'backup_job_{job_id}_status'
		status_data = {'doctypes': []}

		# Initialize all doctypes with 'pending' status
		for doctype_name in doctypes:
			table_info = get_table_size(doctype_name)
			status_data['doctypes'].append({
				'doctype': doctype_name,
				'table_name': f'tab{doctype_name}',
				'status': 'pending',
				'size_mb': table_info['size_mb'],
				'records': 0,
				'type': 'doctype',
				'started_at': frappe.utils.now(),
				'updated_at': frappe.utils.now(),
				'error': None
			})

		# Initialize site components (appended after doctype rows)
		for comp in (site_components or []):
			meta = _SITE_COMPONENT_META.get(comp, {'label': comp, 'icon': comp})
			status_data['doctypes'].append({
				'doctype': meta['label'],
				'table_name': meta['icon'],
				'status': 'pending',
				'size_mb': 0,
				'records': 0,
				'type': 'site_component',
				'component_key': comp,
				'started_at': frappe.utils.now(),
				'updated_at': frappe.utils.now(),
				'error': None
			})

		frappe.cache().set_value(status_key, json.dumps(status_data), expires_in_sec=50400)
	except Exception as e:
		safe_log_error(f"Error initializing doctype status: {str(e)}")


def update_doctype_status(job_id, doctype_name, status, size_mb=0, records=0, error_msg=None):
	"""Update the status of a specific doctype in the backup job

	Args:
		job_id: Unique job identifier
		doctype_name: Name of the DocType
		status: Status (processing, completed, failed)
		size_mb: Size of the table in MB
		records: Number of records
		error_msg: Error message if failed
	"""
	try:
		# Get or create detailed status tracking
		status_key = f'backup_job_{job_id}_status'
		status_data = frappe.cache().get_value(status_key)

		if status_data:
			status_data = json.loads(status_data)
		else:
			status_data = {'doctypes': []}

		# Find existing entry or create new one
		existing_entry = None
		for entry in status_data['doctypes']:
			if entry['doctype'] == doctype_name:
				existing_entry = entry
				break

		if existing_entry:
			old_status = existing_entry.get('status')
			existing_entry['status'] = status
			if size_mb > 0:
				existing_entry['size_mb'] = size_mb
			existing_entry['records'] = records
			existing_entry['updated_at'] = frappe.utils.now()
			if error_msg:
				existing_entry['error'] = error_msg
			# Log status transitions for debugging
			if old_status != status:
				logger.info(f"Doctype {doctype_name}: {old_status} → {status} (records: {records})")
		else:
			status_data['doctypes'].append({
				'doctype': doctype_name,
				'table_name': f'tab{doctype_name}',
				'status': status,
				'size_mb': size_mb,
				'records': records,
				'type': 'doctype',
				'started_at': frappe.utils.now(),
				'updated_at': frappe.utils.now(),
				'error': error_msg
			})
			logger.info(f"Doctype {doctype_name}: initialized with status {status} (records: {records})")

		# Save back to cache with extended expiration
		# Use retry mechanism to handle cache write failures
		max_retries = 3
		for attempt in range(max_retries):
			try:
				frappe.cache().set_value(status_key, json.dumps(status_data), expires_in_sec=50400)

				# Verify cache write succeeded
				verify = frappe.cache().get_value(status_key)
				if verify:
					break  # Success
				else:
					if attempt < max_retries - 1:
						import time
						time.sleep(0.1 * (attempt + 1))  # Exponential backoff
						logger.warning(f"Cache write verification failed for {doctype_name}, retrying... (attempt {attempt + 1}/{max_retries})")
					else:
						logger.error(f"Failed to persist status update for {doctype_name} to cache after {max_retries} attempts!")
			except Exception as cache_err:
				if attempt < max_retries - 1:
					import time
					time.sleep(0.1 * (attempt + 1))
					logger.warning(f"Cache error for {doctype_name}: {str(cache_err)}, retrying... (attempt {attempt + 1}/{max_retries})")
				else:
					logger.error(f"Cache error for {doctype_name} after {max_retries} attempts: {str(cache_err)}")

	except Exception as e:
		logger.error(f"Error updating doctype status for {doctype_name}: {str(e)}")
		safe_log_error(f"Error updating doctype status for {doctype_name}: {str(e)}")


def finalize_backup_status(job_id, selected_doctypes, backed_up_doctypes):
	"""Finalize status for all doctypes that were successfully backed up (JSON format)

	This function ensures all doctypes that made it into the backup are marked as completed,
	even if their individual status updates didn't persist properly during processing.

	Args:
		job_id: Unique job identifier
		selected_doctypes: List of doctype names that were selected for backup (unused, kept for API compatibility)
		backed_up_doctypes: List of doctype entries from the backup data
	"""
	try:
		# Note: selected_doctypes parameter kept for API compatibility
		_ = selected_doctypes  # Suppress unused warning
		status_key = f'backup_job_{job_id}_status'
		status_data = frappe.cache().get_value(status_key)

		if status_data:
			status_data = json.loads(status_data)
		else:
			status_data = {'doctypes': []}

		# Create a map of backed up doctypes with their record counts
		backed_up_map = {}
		for dt_entry in backed_up_doctypes:
			doctype_name = dt_entry.get('doctype')
			record_count = dt_entry.get('record_count', 0)
			backed_up_map[doctype_name] = record_count

		# Update status for all doctypes that were successfully backed up
		for entry in status_data['doctypes']:
			doctype_name = entry['doctype']
			# If this doctype is in the backup and not already marked as completed/failed
			if doctype_name in backed_up_map and entry['status'] not in ['completed', 'failed']:
				entry['status'] = 'completed'
				entry['records'] = backed_up_map[doctype_name]
				entry['updated_at'] = frappe.utils.now()

		# Save updated status
		frappe.cache().set_value(status_key, json.dumps(status_data), expires_in_sec=50400)

		logger.info(f"Finalized backup status for job {job_id}: {len(backed_up_map)} doctypes")

	except Exception as e:
		safe_log_error(f"Error finalizing backup status: {str(e)}")


def finalize_sql_backup_status(job_id, doctypes, record_counts):
	"""Finalize status for SQL/CSV backups - mark all non-failed doctypes as completed with record counts

	Args:
		job_id: Unique job identifier
		doctypes: List of all doctype names that were in the backup
		record_counts: Dictionary mapping doctype names to their record counts
	"""
	try:
		status_key = f'backup_job_{job_id}_status'
		status_data = frappe.cache().get_value(status_key)

		if status_data:
			status_data = json.loads(status_data)
		else:
			status_data = {'doctypes': []}

		# Mark all doctypes that aren't already failed as completed with proper record counts
		for entry in status_data['doctypes']:
			doctype_name = entry['doctype']
			if entry['status'] not in ['completed', 'failed']:
				entry['status'] = 'completed'
				entry['updated_at'] = frappe.utils.now()
				# Update with actual record count if available
				if doctype_name in record_counts:
					entry['records'] = record_counts[doctype_name]

		# Save updated status
		frappe.cache().set_value(status_key, json.dumps(status_data), expires_in_sec=50400)

		logger.info(f"Finalized SQL/CSV backup status for job {job_id}: {len(doctypes)} doctypes, total {sum(record_counts.values())} records")

	except Exception as e:
		safe_log_error(f"Error finalizing SQL backup status: {str(e)}")


@frappe.whitelist()
def debug_job_data(job_id):
	"""Debug function to get full job data for troubleshooting

	Args:
		job_id: Unique job identifier

	Returns:
		dict: Full job data from cache and database
	"""
	try:
		# Check cache
		cache_data = frappe.cache().get_value(f'backup_job_{job_id}')
		cache_job_info = json.loads(cache_data) if cache_data else None

		# Check database
		db_job_info = get_backup_job_from_db(job_id)

		# Check if file exists
		file_exists = False
		file_path = None
		file_size = None

		if cache_job_info and cache_job_info.get('file_path'):
			file_path = cache_job_info.get('file_path')
			file_exists = os.path.exists(file_path)
			if file_exists:
				file_size = os.path.getsize(file_path)
		elif db_job_info and db_job_info.get('file_path'):
			file_path = db_job_info.get('file_path')
			file_exists = os.path.exists(file_path)
			if file_exists:
				file_size = os.path.getsize(file_path)

		return {
			'success': True,
			'cache_exists': bool(cache_data),
			'cache_data': cache_job_info,
			'db_exists': bool(db_job_info),
			'db_data': db_job_info,
			'file_path': file_path,
			'file_exists': file_exists,
			'file_size': file_size,
			'file_size_mb': round(file_size / 1024 / 1024, 2) if file_size else None
		}
	except Exception as e:
		logger.error(f"Error in debug_job_data: {str(e)}")
		return {
			'success': False,
			'error': str(e)
		}


@frappe.whitelist()
def get_detailed_status(job_id):
	"""Get detailed status of backup job including per-doctype information

	Args:
		job_id: Unique job identifier

	Returns:
		dict: Detailed status information
	"""
	try:
		logger.info(f"=== get_detailed_status called with job_id='{job_id}' ===")

		# Validate job_id
		if not job_id or job_id == 'undefined' or job_id == 'null':
			logger.error(f"get_detailed_status called with invalid job_id: '{job_id}'")
			return {'success': False, 'error': 'Job ID is required'}

		logger.info(f"Checking detailed status for job: {job_id}")

		# Get main job data - try cache first, then database
		cache_data = frappe.cache().get_value(f'backup_job_{job_id}')
		if cache_data:
			try:
				job_data = json.loads(cache_data)
				logger.info(f"Job {job_id} found in cache with status: {job_data.get('status')}")
			except json.JSONDecodeError as e:
				logger.error(f"Failed to parse job data from cache for {job_id}: {str(e)}")
				job_data = {}
		else:
			# Fallback to database
			logger.info(f"Job {job_id} not in cache, checking database")
			job_data = get_backup_job_from_db(job_id)
			if not job_data:
				logger.warning(f"Job {job_id} not found in cache or database")
				return {
					'success': False,
					'error': f'Backup job {job_id} not found. It may have expired or was never created.'
				}
			logger.info(f"Job {job_id} found in database with status: {job_data.get('status')}")

		# Get detailed doctype status
		status_key = f'backup_job_{job_id}_status'
		status_data = frappe.cache().get_value(status_key)

		if status_data:
			try:
				status_data = json.loads(status_data)
				logger.debug(f"Job {job_id} has {len(status_data.get('doctypes', []))} doctypes in status")
			except json.JSONDecodeError as e:
				logger.error(f"Failed to parse status data from cache for {job_id}: {str(e)}")
				status_data = {'doctypes': []}
		else:
			logger.debug(f"No detailed status data in cache for job {job_id}")
			status_data = {'doctypes': []}

		# Calculate summary statistics
		total_doctypes = len(status_data.get('doctypes', []))
		completed = sum(1 for d in status_data.get('doctypes', []) if d.get('status') == 'completed')
		failed = sum(1 for d in status_data.get('doctypes', []) if d.get('status') == 'failed')
		processing = sum(1 for d in status_data.get('doctypes', []) if d.get('status') == 'processing')
		pending = sum(1 for d in status_data.get('doctypes', []) if d.get('status') == 'pending')
		total_size_mb = sum(d.get('size_mb', 0) for d in status_data.get('doctypes', []))
		total_records = sum(d.get('records', 0) for d in status_data.get('doctypes', []))

		# Log summary for debugging
		logger.info(f"Job {job_id} summary: total={total_doctypes}, completed={completed}, failed={failed}, processing={processing}, pending={pending}")

		return {
			'success': True,
			'job_data': job_data,
			'detailed_status': status_data.get('doctypes', []),
			'summary': {
				'total_doctypes': total_doctypes,
				'completed': completed,
				'failed': failed,
				'processing': processing,
				'pending': pending,
				'total_size_mb': round(total_size_mb, 2),
				'total_records': total_records
			}
		}
	except Exception as e:
		import traceback
		error_details = traceback.format_exc()
		logger.error(f"Error getting detailed status for job {job_id}: {str(e)}\n{error_details}")
		safe_log_error(f"Error getting detailed status for job {job_id}: {str(e)}\n{error_details}", "Backup Job Status Error")
		return {'success': False, 'error': f'Failed to get job status: {str(e)}'}

