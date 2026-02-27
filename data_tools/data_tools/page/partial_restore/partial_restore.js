frappe.pages['partial_restore'].on_page_load = function(wrapper) {
	var page = frappe.ui.make_app_page({
		parent: wrapper,
		title: 'Partial Restore',
		single_column: true
	});

	new PartialRestorePage(page);
}

class PartialRestorePage {
	constructor(page) {
		this.page = page;
		this.backup_data = null;
		this.file_data = null;
		this.filename = null;
		this.selected_doctypes = [];
		this.selected_site_components = [];
		this.make_page();
	}

	make_page() {
		this.page.add_inner_button('CLI Restore Commands', () => {
			this.show_cli_help();
		});

		this.page.main.html(`
			<div class="partial-restore-container">
				<div class="frappe-card">
					<div class="frappe-card-head">
						<h4>Upload Backup File</h4>
						<p class="text-muted small" style="margin:5px 0 0 0;">
							Supports ZIP (JSON or SQL+site components) and plain .sql files.
							For very large files use <a href="#" id="cli-help-link">CLI commands</a>.
						</p>
					</div>
					<div class="frappe-card-body">
						<div class="form-group">
							<label>Select Backup File (.zip or .sql)</label>
							<div id="file-upload"></div>
							<p class="help-box small text-muted">
								Upload a ZIP backup (may contain DocTypes + site_config / private_files / public_files)
								or a plain SQL file. File size limit removed.
							</p>
						</div>
					</div>
				</div>

				<div class="frappe-card" id="preview-card" style="display:none;margin-top:20px;">
					<div class="frappe-card-head">
						<h4>Backup Preview</h4>
					</div>
					<div class="frappe-card-body">
						<div id="backup-info"></div>
						<div id="site-components-section" style="display:none;margin-bottom:18px;"></div>
						<div id="doctype-list"></div>
						<div class="form-group" style="margin-top:20px;">
							<button class="btn btn-primary btn-sm" id="restore-btn">
								<span class="fa fa-upload"></span> Restore Backup
							</button>
							<button class="btn btn-default btn-sm" id="cancel-btn" style="margin-left:6px;">
								Cancel
							</button>
							<span id="restore-status" class="text-muted" style="margin-left:15px;"></span>
						</div>
					</div>
				</div>

				<div class="frappe-card" id="log-card" style="display:none;margin-top:20px;">
					<div class="frappe-card-head">
						<h4>Restore Log</h4>
					</div>
					<div class="frappe-card-body">
						<div id="restore-log"></div>
					</div>
				</div>
			</div>
		`);

		this.setup_file_upload();
		this.setup_handlers();
	}

	setup_file_upload() {
		const container = this.page.main.find('#file-upload');

		this.file_upload = frappe.ui.form.make_control({
			parent: container,
			df: {
				fieldtype: 'Attach',
				fieldname: 'backup_file',
				label: 'Backup File',
				options: {
					restrictions: {
						max_file_size: null,
						allowed_file_types: ['.zip', '.sql', '.gz']
					}
				},
				onchange: () => {
					const file = this.file_upload.get_value();
					if (file) {
						this.handle_file_upload(file);
					}
				}
			},
			render_input: true
		});

		// Override to handle file directly without size restrictions
		setTimeout(() => {
			const file_input = container.find('input[type="file"]');
			if (file_input.length) {
				file_input.off('change').on('change', (e) => {
					const file = e.target.files[0];
					if (file) {
						this.handle_direct_file_upload(file);
					}
				});
			}
		}, 100);
	}

	handle_direct_file_upload(file) {
		this.filename = file.name;
		const file_size_mb = (file.size / (1024 * 1024)).toFixed(2);
		frappe.show_alert({ message: __(`Reading file: ${this.filename} (${file_size_mb} MB)`), indicator: 'blue' }, 5);

		const reader = new FileReader();
		reader.onload = (e) => {
			this.file_data = e.target.result;
			frappe.show_alert({ message: __('File loaded successfully'), indicator: 'green' }, 3);
			this.parse_backup_file();
		};
		reader.onerror = () => {
			frappe.msgprint(__('Error reading file. Please try again.'));
		};
		reader.readAsDataURL(file);
	}

	handle_file_upload(file_url) {
		fetch(file_url)
			.then(response => response.blob())
			.then(blob => {
				const reader = new FileReader();
				reader.onload = (e) => {
					this.file_data = e.target.result;
					this.filename = file_url.split('/').pop();
					this.parse_backup_file();
				};
				reader.readAsDataURL(blob);
			})
			.catch(err => frappe.msgprint(__('Error reading file: ' + err.message)));
	}

	parse_backup_file() {
		frappe.call({
			method: 'data_tools.data_tools.page.partial_restore.partial_restore.parse_backup_file',
			args: { file_data: this.file_data, filename: this.filename },
			freeze: true,
			freeze_message: __('Parsing backup file...'),
			callback: (r) => {
				if (r.message && r.message.success) {
					this.backup_data = r.message;
					this.show_preview();
				} else {
					frappe.msgprint(__('Error parsing backup file: ' + (r.message.error || 'Unknown error')));
				}
			}
		});
	}

	show_preview() {
		const backup_info = this.backup_data.backup_info || {};
		const doctypes = this.backup_data.doctypes || [];
		const file_type = this.backup_data.file_type || 'json';
		const site_components = this.backup_data.site_components || [];

		// ── Backup info header ────────────────────────────────────────────
		const type_label = {
			'json': 'ZIP (JSON DocTypes)',
			'sql': 'SQL (Database Dump)',
			'sql_zip': 'ZIP (SQL + Site Components)',
			'zip': 'ZIP (Site Components only)'
		}[file_type] || file_type.toUpperCase();

		this.page.main.find('#backup-info').html(`
			<div class="alert alert-info" style="margin-bottom:15px;">
				<strong>File Type:</strong> ${type_label}
			</div>
			<div class="row" style="margin-bottom:10px;">
				<div class="col-md-6">
					<p style="margin:3px 0;"><strong>Created By:</strong> ${backup_info.created_by || 'Unknown'}</p>
					<p style="margin:3px 0;"><strong>Creation Date:</strong> ${backup_info.creation_date || 'Unknown'}</p>
				</div>
				<div class="col-md-6">
					<p style="margin:3px 0;"><strong>Frappe Version:</strong> ${backup_info.frappe_version || 'Unknown'}</p>
					<p style="margin:3px 0;"><strong>Total Records:</strong> ${backup_info.total_records || 0}</p>
				</div>
			</div>
		`);

		// ── Site Components section ───────────────────────────────────────
		const sc_section = this.page.main.find('#site-components-section');
		if (site_components.length > 0) {
			const comp_html = site_components.map(comp => `
				<div class="col-sm-4" style="margin-bottom:8px;">
					<label style="font-weight:normal;cursor:pointer;display:flex;align-items:center;gap:6px;">
						<input type="checkbox" class="site-comp-restore-check" value="${comp.key}" checked>
						<span>
							${comp.key === 'site_config' ? '<span class="fa fa-cog text-primary"></span>' : ''}
							${comp.key === 'private_files' ? '<span class="fa fa-lock text-danger"></span>' : ''}
							${comp.key === 'public_files' ? '<span class="fa fa-folder-open text-success"></span>' : ''}
							<strong>${comp.label}</strong>
						</span>
						<span class="text-muted small">(${comp.file_count} file${comp.file_count !== 1 ? 's' : ''})</span>
					</label>
				</div>
			`).join('');

			sc_section.html(`
				<div style="border:1px solid #d1d8dd;border-radius:6px;padding:14px;background:#fafbfc;">
					<div style="margin-bottom:8px;">
						<strong><span class="fa fa-cloud text-muted"></span> Site Components in this backup</strong>
						<span class="text-muted small" style="margin-left:8px;">Select which to restore</span>
					</div>
					<div class="row">${comp_html}</div>
					${site_components.some(c => c.key === 'site_config') ? `
					<p class="text-muted" style="font-size:11px;margin:8px 0 0 0;">
						<span class="fa fa-exclamation-triangle text-warning"></span>
						<em>Restoring site_config.json will overwrite your current DB credentials.
						A .bak copy is saved automatically before overwriting.</em>
					</p>` : ''}
				</div>
			`).show();

			// Setup site component checkbox handlers
			sc_section.find('.site-comp-restore-check').on('change', () => this.update_selected_site_components());
			this.update_selected_site_components();
		} else {
			sc_section.hide();
			this.selected_site_components = [];
		}

		// ── DocTypes section ──────────────────────────────────────────────
		if (doctypes.length > 0) {
			const table_html = `
				<div style="margin-bottom:10px;">
					<label>
						<input type="checkbox" id="select-all-doctypes" style="margin-right:5px;">
						<strong>Select All DocTypes</strong>
					</label>
					<span class="text-muted small" style="margin-left:10px;">
						(Select specific DocTypes or restore all)
					</span>
				</div>
				<table class="table table-bordered" style="margin-top:10px;">
					<thead>
						<tr>
							<th width="40"><input type="checkbox" id="header-checkbox" style="display:none;"></th>
							<th>DocType</th>
							<th>Records</th>
						</tr>
					</thead>
					<tbody>
						${doctypes.map((dt, idx) => `
							<tr>
								<td><input type="checkbox" class="doctype-checkbox" data-doctype="${dt.doctype}" id="doctype-${idx}"></td>
								<td><label for="doctype-${idx}" style="margin:0;cursor:pointer;">${dt.doctype}</label></td>
								<td>${dt.record_count}</td>
							</tr>
						`).join('')}
					</tbody>
					<tfoot>
						<tr>
							<th></th>
							<th>Total: ${doctypes.length} DocTypes</th>
							<th>${doctypes.reduce((s, dt) => s + dt.record_count, 0)} Records</th>
						</tr>
					</tfoot>
				</table>
			`;
			this.page.main.find('#doctype-list').html(table_html);
			this.setup_checkbox_handlers();
		} else {
			this.page.main.find('#doctype-list').html(
				'<p class="text-muted"><em>No DocType data in this backup. Only site components will be restored.</em></p>'
			);
		}

		this.page.main.find('#preview-card').show();
	}

	setup_checkbox_handlers() {
		this.page.main.find('#select-all-doctypes').on('change', (e) => {
			this.page.main.find('.doctype-checkbox').prop('checked', e.target.checked);
			this.update_selected_doctypes();
		});

		this.page.main.find('.doctype-checkbox').on('change', () => {
			this.update_selected_doctypes();
			const total = this.page.main.find('.doctype-checkbox').length;
			const checked = this.page.main.find('.doctype-checkbox:checked').length;
			this.page.main.find('#select-all-doctypes').prop('checked', total === checked);
		});
	}

	update_selected_doctypes() {
		this.selected_doctypes = [];
		this.page.main.find('.doctype-checkbox:checked').each((i, elem) => {
			this.selected_doctypes.push($(elem).data('doctype'));
		});
	}

	update_selected_site_components() {
		this.selected_site_components = [];
		this.page.main.find('.site-comp-restore-check:checked').each((i, elem) => {
			this.selected_site_components.push($(elem).val());
		});
	}

	setup_handlers() {
		// Delegate so it works even after re-render
		this.page.main.on('click', '#restore-btn', () => this.restore_backup());
		this.page.main.on('click', '#cancel-btn', () => this.reset());
	}

	restore_backup() {
		const has_doctypes = this.selected_doctypes.length > 0;
		const has_site_comps = this.selected_site_components.length > 0;
		const backup_has_doctypes = (this.backup_data.doctypes || []).length > 0;

		// Nothing selected at all
		if (!has_doctypes && !has_site_comps && backup_has_doctypes) {
			frappe.msgprint(__('Please select at least one DocType or site component to restore.'));
			return;
		}

		// If specific doctypes selected, check dependencies first
		if (has_doctypes) {
			frappe.call({
				method: 'data_tools.data_tools.page.partial_restore.partial_restore.get_doctype_dependencies',
				args: { doctypes: this.selected_doctypes },
				callback: (r) => {
					if (r.message && r.message.has_dependencies) {
						this.show_dependency_dialog(r.message);
					} else {
						this.confirm_and_restore();
					}
				}
			});
		} else {
			this.confirm_and_restore();
		}
	}

	confirm_and_restore() {
		const dt_count = this.selected_doctypes.length;
		const sc_count = this.selected_site_components.length;
		const backup_has_doctypes = (this.backup_data.doctypes || []).length > 0;

		let parts = [];
		if (dt_count > 0) {
			parts.push(`${dt_count} DocType(s)`);
		} else if (backup_has_doctypes) {
			parts.push('all DocTypes');
		}
		if (sc_count > 0) {
			parts.push(`${sc_count} site component(s) (${this.selected_site_components.join(', ')})`);
		}

		const restore_message = parts.length
			? __(`Restore ${parts.join(' and ')} from backup?`)
			: __('Restore backup?');

		frappe.confirm(restore_message, () => {
			const status_elem = this.page.main.find('#restore-status');
			status_elem.html('<span class="text-primary"><span class="fa fa-spinner fa-spin"></span> Starting restore job...</span>');

			frappe.call({
				method: 'data_tools.data_tools.page.partial_restore.partial_restore.start_restore_job',
				args: {
					file_data: this.file_data,
					filename: this.filename,
					selected_doctypes: dt_count > 0 ? JSON.stringify(this.selected_doctypes) : null,
					selected_site_components: sc_count > 0 ? JSON.stringify(this.selected_site_components) : null
				},
				callback: (r) => {
					if (r.message && r.message.success && r.message.job_id) {
						this.job_id = r.message.job_id;
						status_elem.html(`
							<span class="text-primary">
								<span class="fa fa-spinner fa-spin"></span>
								Restore in progress... Please wait.
							</span>`);
						this.poll_restore_job_status();
					} else {
						status_elem.html('<span class="text-danger">Failed to start restore job</span>');
						frappe.msgprint(__('Error starting restore. Please try again.'));
					}
				},
				error: () => {
					status_elem.html('<span class="text-danger">Failed to start restore job</span>');
					frappe.msgprint(__('Error starting restore. Please check the error log.'));
				}
			});
		});
	}

	poll_restore_job_status() {
		const status_elem = this.page.main.find('#restore-status');

		const check_status = () => {
			frappe.call({
				method: 'data_tools.data_tools.page.partial_restore.partial_restore.get_restore_job_status',
				args: { job_id: this.job_id },
				callback: (r) => {
					if (!r.message) return;
					const job_data = r.message;

					if (job_data.status === 'completed') {
						const result = job_data.result;
						this.show_restore_log(result);
						status_elem.html(`
							<span class="text-success">
								<span class="fa fa-check"></span>
								Restore completed: ${result.summary.success} successful, ${result.summary.errors} errors
							</span>`);
						frappe.show_alert({ message: __('Backup restored successfully'), indicator: 'green' }, 5);

					} else if (job_data.status === 'failed') {
						status_elem.html('<span class="text-danger">Restore failed</span>');
						frappe.msgprint(__('Error restoring backup: ' + (job_data.error || 'Unknown error')));

					} else if (job_data.status === 'running' || job_data.status === 'queued') {
						status_elem.html(`
							<span class="text-primary">
								<span class="fa fa-spinner fa-spin"></span>
								${job_data.progress || 'Processing...'}
							</span>`);
						setTimeout(check_status, 2000);

					} else {
						status_elem.html('<span class="text-warning">Unknown job status</span>');
					}
				},
				error: () => {
					status_elem.html('<span class="text-danger">Error checking job status</span>');
				}
			});
		};

		check_status();
	}

	show_restore_log(result) {
		const log = result.restore_log || [];
		const log_html = `
			<div style="margin-bottom:16px;">
				<span class="badge" style="background:#28a745;font-size:13px;">${result.summary.success} Successful</span>
				<span class="badge" style="background:#dc3545;font-size:13px;margin-left:6px;">${result.summary.errors} Errors</span>
			</div>
			<table class="table table-bordered table-sm">
				<thead>
					<tr>
						<th>Name</th>
						<th width="90">Status</th>
						<th>Message</th>
					</tr>
				</thead>
				<tbody>
					${log.map(entry => `
						<tr>
							<td>
								${this._is_site_comp_entry(entry.doctype)
									? `<span class="fa fa-cloud text-muted" style="margin-right:4px;"></span><em>${entry.doctype}</em>`
									: `<strong>${entry.doctype}</strong>`}
							</td>
							<td>
								<span class="badge" style="background:${this.get_status_color(entry.status)};">
									${entry.status}
								</span>
							</td>
							<td style="font-size:12px;">${entry.message || ''}</td>
						</tr>
					`).join('')}
				</tbody>
			</table>
		`;
		this.page.main.find('#restore-log').html(log_html);
		this.page.main.find('#log-card').show();
		// Scroll to log
		this.page.main.find('#log-card')[0].scrollIntoView({ behavior: 'smooth' });
	}

	_is_site_comp_entry(name) {
		return ['Site Config', 'Private Files', 'Public Files'].includes(name);
	}

	get_status_color(status) {
		return {
			'success': '#28a745',
			'error': '#dc3545',
			'warning': '#ffc107',
			'partial': '#fd7e14',
			'info': '#17a2b8'
		}[status] || '#6c757d';
	}

	show_dependency_dialog(dependency_data) {
		const dep_list = dependency_data.all_new_dependencies || [];
		const dep_by_doctype = dependency_data.dependencies_by_doctype || {};

		let dep_html = '<div style="max-height:250px;overflow-y:auto;border:1px solid #d1d8dd;padding:10px;border-radius:4px;background:#f9f9f9;margin-bottom:10px;">';
		for (let doctype in dep_by_doctype) {
			const deps = dep_by_doctype[doctype];
			if (deps.length > 0) {
				dep_html += `<div style="margin:6px 0;">
					<strong>${doctype}</strong> depends on
					${deps.map(d => `<span class="badge" style="background:#f39c12;color:white;margin:2px;">${d}</span>`).join(' ')}
				</div>`;
			}
		}
		dep_html += `</div><p class="text-muted small">Found ${dep_list.length} dependent DocType(s) not in your selection.</p>`;

		let dep_checks_html = `
			<div style="max-height:220px;overflow-y:auto;border:1px solid #d1d8dd;padding:10px;border-radius:4px;background:#fff;margin-bottom:6px;">
				<div style="margin-bottom:8px;">
					<label style="font-weight:normal;">
						<input type="checkbox" id="select-all-deps-restore" checked style="margin-right:5px;">
						<strong>Select All</strong>
					</label>
				</div>
				<hr style="margin:5px 0;">
				${dep_list.map(dep => `
					<div style="margin:5px 0;">
						<label style="font-weight:normal;display:flex;align-items:center;gap:8px;">
							<input type="checkbox" class="dep-checkbox-restore" data-doctype="${dep}" checked>
							<span>${dep}</span>
						</label>
					</div>
				`).join('')}
			</div>
			<p class="text-muted small"><strong>Note:</strong> Unchecking dependencies may cause restore errors.</p>
		`;

		const dep_dialog = new frappe.ui.Dialog({
			title: __('Dependencies Detected'),
			fields: [
				{ fieldtype: 'HTML', options: dep_html },
				{ fieldtype: 'HTML', options: dep_checks_html }
			],
			primary_action_label: __('Continue'),
			primary_action: () => {
				const selected_deps = [];
				dep_dialog.$wrapper.find('.dep-checkbox-restore:checked').each(function() {
					selected_deps.push($(this).data('doctype'));
				});
				dep_dialog.hide();

				if (selected_deps.length > 0) {
					this.selected_doctypes = [...new Set([...this.selected_doctypes, ...selected_deps])];
					frappe.show_alert({ message: __(`Added ${selected_deps.length} dependency(s) to restore`), indicator: 'green' }, 3);
				} else if (dep_list.length > 0) {
					frappe.show_alert({ message: __('Proceeding without dependencies. This may cause errors.'), indicator: 'orange' }, 5);
				}
				this.confirm_and_restore();
			}
		});

		dep_dialog.show();

		dep_dialog.$wrapper.find('#select-all-deps-restore').on('change', function() {
			dep_dialog.$wrapper.find('.dep-checkbox-restore').prop('checked', $(this).is(':checked'));
		});
		dep_dialog.$wrapper.find('.dep-checkbox-restore').on('change', function() {
			const total = dep_dialog.$wrapper.find('.dep-checkbox-restore').length;
			const checked = dep_dialog.$wrapper.find('.dep-checkbox-restore:checked').length;
			dep_dialog.$wrapper.find('#select-all-deps-restore').prop('checked', total === checked);
		});
	}

	reset() {
		this.backup_data = null;
		this.file_data = null;
		this.filename = null;
		this.selected_doctypes = [];
		this.selected_site_components = [];
		this.page.main.find('#preview-card').hide();
		this.page.main.find('#log-card').hide();
		this.page.main.find('#site-components-section').hide();
		this.file_upload.set_value('');
	}

	show_cli_help() {
		const help_dialog = new frappe.ui.Dialog({
			title: __('CLI Restore Commands & Server Configuration'),
			size: 'extra-large',
			fields: [
				{
					fieldtype: 'HTML',
					options: `
						<div style="padding:15px;">
							<h4><i class="fa fa-terminal"></i> Restore Large Backups via CLI</h4>
							<p class="text-muted">For large backups that cause nginx timeout errors, use these CLI commands.</p>

							<div class="alert alert-info">
								<strong>Note:</strong> File size restrictions have been removed from this page.
								Configure your server for very large files using the section below.
							</div>

							<hr>
							<h5>0. Server Configuration for Large File Uploads</h5>
							<pre style="background:#f8f9fa;padding:10px;border-radius:4px;overflow-x:auto;"><code># Nginx config (client_max_body_size 0 = unlimited)
sudo nano /etc/nginx/sites-available/frappe-bench
client_max_body_size 0;
proxy_read_timeout 3600s;

# Frappe site_config.json
{"max_file_size": 10485760000, "http_timeout": 3600}

# Restart
bench restart && sudo systemctl reload nginx</code></pre>

							<hr>
							<h5>1. Restore Full Site Backup</h5>
							<pre style="background:#f8f9fa;padding:10px;border-radius:4px;overflow-x:auto;"><code>bench --site [site-name] restore /path/to/database.sql.gz
bench --site [site-name] restore /path/to/database.sql.gz \
  --with-public-files /path/to/files.tar \
  --with-private-files /path/to/private-files.tar</code></pre>

							<h5>2. Restore SQL Backup (Direct MySQL)</h5>
							<pre style="background:#f8f9fa;padding:10px;border-radius:4px;overflow-x:auto;"><code>mysql -u [db_user] -p[db_password] [db_name] < backup.sql
gunzip < backup.sql.gz | mysql -u [db_user] -p[db_password] [db_name]</code></pre>

							<h5>3. Restore Site Components from ZIP</h5>
							<pre style="background:#f8f9fa;padding:10px;border-radius:4px;overflow-x:auto;"><code># Extract site_config
unzip backup.zip site_config/site_config.json -d /tmp/restore
cp /tmp/restore/site_config/site_config.json sites/[site-name]/site_config.json

# Extract private files
unzip backup.zip "private_files/*" -d /tmp/restore
cp -r /tmp/restore/private_files/* sites/[site-name]/private/files/

# Extract public files
unzip backup.zip "public_files/*" -d /tmp/restore
cp -r /tmp/restore/public_files/* sites/[site-name]/public/files/</code></pre>

							<h5>4. Post-Restore Tasks</h5>
							<pre style="background:#f8f9fa;padding:10px;border-radius:4px;overflow-x:auto;"><code>bench --site [site-name] clear-cache
bench --site [site-name] migrate
sudo systemctl restart supervisor</code></pre>

							<div class="alert alert-warning" style="margin-top:10px;">
								<strong>Important:</strong>
								Replace [site-name], [db_user], [db_password], [db_name] with actual values from site_config.json.
								Always run <code>bench migrate</code> after restore.
							</div>
						</div>
					`
				}
			],
			primary_action_label: __('Close')
		});

		help_dialog.show();

		setTimeout(() => {
			this.page.main.find('#cli-help-link').on('click', (e) => {
				e.preventDefault();
				this.show_cli_help();
			});
		}, 100);
	}
}
