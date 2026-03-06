# -*- coding: utf-8 -*-
# Copyright (c) 2025, Admin and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime, get_datetime, add_days, add_months, getdate, get_time
from datetime import datetime, timedelta
import json
import logging

logger = logging.getLogger(__name__)


class BackupSchedule(Document):
	def validate(self):
		"""Validate schedule configuration"""
		# Validate frequency-specific fields
		if self.frequency == "Weekly" and not self.day_of_week:
			frappe.throw("Day of Week is required for weekly schedules")

		if self.frequency == "Monthly":
			if not self.day_of_month:
				frappe.throw("Day of Month is required for monthly schedules")
			if self.day_of_month < 1 or self.day_of_month > 31:
				frappe.throw("Day of Month must be between 1 and 31")

		if self.frequency == "Specific Date" and not self.specific_date:
			frappe.throw("Specific Date is required for specific date schedules")

		# Validate doctypes
		if not self.doctypes_to_backup or len(self.doctypes_to_backup) == 0:
			frappe.throw("Please select at least one DocType to backup")

		# Calculate next run if enabled
		if self.enabled:
			self.calculate_next_run()

	def calculate_next_run(self):
		"""Calculate the next run time based on frequency"""
		now = now_datetime()

		if self.frequency == "Specific Date":
			# For specific date, use the specific date and time
			specific_datetime = get_datetime(f"{self.specific_date} {self.time_of_day}")
			if specific_datetime > now:
				self.next_run = specific_datetime
			else:
				# If specific date has passed, disable the schedule
				self.enabled = 0
				self.next_run = None

		elif self.frequency == "Daily":
			# Calculate next daily run
			today = getdate()
			next_run = get_datetime(f"{today} {self.time_of_day}")

			# If today's time has passed, schedule for tomorrow
			if next_run <= now:
				next_run = add_days(next_run, 1)

			self.next_run = next_run

		elif self.frequency == "Weekly":
			# Calculate next weekly run
			today = getdate()
			current_weekday = today.weekday()  # Monday is 0

			# Map day names to numbers
			day_map = {
				"Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
				"Friday": 4, "Saturday": 5, "Sunday": 6
			}
			target_weekday = day_map.get(self.day_of_week, 0)

			# Calculate days until target day
			days_ahead = target_weekday - current_weekday
			if days_ahead < 0:  # Target day already happened this week
				days_ahead += 7
			elif days_ahead == 0:  # Target day is today
				# Check if time has passed
				next_run = get_datetime(f"{today} {self.time_of_day}")
				if next_run <= now:
					days_ahead = 7

			next_run_date = add_days(today, days_ahead)
			self.next_run = get_datetime(f"{next_run_date} {self.time_of_day}")

		elif self.frequency == "Monthly":
			# Calculate next monthly run
			today = getdate()
			current_day = today.day

			# Try this month first
			try:
				next_run_date = today.replace(day=self.day_of_month)
				next_run = get_datetime(f"{next_run_date} {self.time_of_day}")

				if next_run <= now:
					# Move to next month
					next_run = add_months(next_run, 1)

				self.next_run = next_run
			except ValueError:
				# Day doesn't exist in current month, try next month
				next_month = add_months(today, 1)
				try:
					next_run_date = next_month.replace(day=self.day_of_month)
					self.next_run = get_datetime(f"{next_run_date} {self.time_of_day}")
				except ValueError:
					frappe.throw(f"Invalid day of month: {self.day_of_month}")

	def execute_backup(self):
		"""Execute the backup for this schedule using background job for better performance"""
		try:
			# Get list of doctypes
			doctype_list = [d.doctype_name for d in self.doctypes_to_backup]

			# Import the background job function
			from data_tools.data_tools.page.partial_backup.partial_backup import start_backup_job

			# Parse field transformations if present
			field_transformations = None
			if hasattr(self, 'field_transformations') and self.field_transformations:
				try:
					field_transformations = json.loads(self.field_transformations)
				except (json.JSONDecodeError, ValueError):
					pass

			# Parse table transformations if present
			table_transformations = None
			if hasattr(self, 'table_transformations') and self.table_transformations:
				try:
					table_transformations = json.loads(self.table_transformations)
				except (json.JSONDecodeError, ValueError):
					pass

			# Get site components if configured
			site_components = []
			if hasattr(self, 'include_site_config') and self.include_site_config:
				site_components.append('site_config')
			if hasattr(self, 'include_private_files') and self.include_private_files:
				site_components.append('private_files')
			if hasattr(self, 'include_public_files') and self.include_public_files:
				site_components.append('public_files')

			# Start background backup job (non-blocking, handles large datasets efficiently)
			result = start_backup_job(
				doctypes=doctype_list,
				export_format=self.export_format,
				include_files=getattr(self, 'include_files', False),
				field_transformations=field_transformations,
				table_transformations=table_transformations,
				site_components=site_components if site_components else None
			)

			# Store the job_id for tracking
			job_id = result.get('job_id')

			# Update status to show job is running
			self.last_run = now_datetime()
			self.last_status = "Running"
			self.error_log = f"Backup job started: {job_id}\nStatus: Job is running in background\nMonitor progress in Partial Backup page"

			# Store job_id for later reference
			if not hasattr(self, 'last_job_id'):
				# Add custom field to track last job ID
				self.db_set('last_job_id', job_id, update_modified=False)
			else:
				self.last_job_id = job_id

			# Calculate next run
			self.calculate_next_run()
			self.save(ignore_permissions=True)

			frappe.logger().info(f"Scheduled backup '{self.name}' started as background job {job_id}")

			return {
				'success': True,
				'job_id': job_id,
				'message': 'Backup job started in background. Check job status for completion.'
			}

		except Exception as e:
			# Update error status
			self.last_run = now_datetime()
			self.last_status = "Failed"
			self.error_log = f"Failed to start backup: {str(e)}"
			self.save(ignore_permissions=True)

			frappe.log_error(
				f"Scheduled backup '{self.name}' failed to start: {str(e)}",
				"Scheduled Backup Error"
			)

			return {
				'success': False,
				'error': str(e)
			}


@frappe.whitelist()
def run_backup_now(schedule_name):
	"""Manually trigger a backup schedule (runs as background job)"""
	schedule = frappe.get_doc("Backup Schedule", schedule_name)

	if not schedule.enabled:
		frappe.throw("This schedule is disabled. Please enable it first.")

	result = schedule.execute_backup()

	if result.get('success'):
		frappe.msgprint(
			f"Backup job started successfully!<br>"
			f"Job ID: {result.get('job_id')}<br>"
			f"Monitor progress in the Partial Backup page.",
			title="Backup Started",
			indicator="green"
		)
		return {
			'success': True,
			'job_id': result.get('job_id'),
			'schedule': schedule.as_dict()
		}
	else:
		frappe.throw(f"Failed to start backup: {result.get('error')}")


@frappe.whitelist()
def check_job_status(schedule_name):
	"""Check the status of the last backup job for a schedule

	Args:
		schedule_name: Name of the backup schedule

	Returns:
		dict: Job status information
	"""
	try:
		schedule = frappe.get_doc("Backup Schedule", schedule_name)

		# Get last job ID
		last_job_id = schedule.get('last_job_id')
		if not last_job_id:
			return {
				'success': False,
				'message': 'No backup job found for this schedule'
			}

		# Import get_job_status function
		from data_tools.data_tools.page.partial_backup.partial_backup import get_job_status

		# Get job status
		job_status = get_job_status(last_job_id)

		# Update schedule status if job completed
		if job_status.get('status') == 'completed':
			schedule.last_status = 'Success'
			schedule.error_log = (
				f"Backup completed successfully\n"
				f"Filename: {job_status.get('filename')}\n"
				f"Total DocTypes: {job_status.get('total_doctypes')}\n"
				f"Total Records: {job_status.get('total_records')}\n"
				f"Completed at: {job_status.get('completed_at')}"
			)
			schedule.save(ignore_permissions=True)
		elif job_status.get('status') == 'failed':
			schedule.last_status = 'Failed'
			schedule.error_log = f"Backup failed: {job_status.get('error')}"
			schedule.save(ignore_permissions=True)

		return {
			'success': True,
			'job_status': job_status,
			'schedule_status': schedule.last_status
		}

	except Exception as e:
		frappe.log_error(f"Error checking job status: {str(e)}", "Backup Schedule Job Status")
		return {
			'success': False,
			'error': str(e)
		}
