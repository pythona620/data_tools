# API Test Instructions

## To test if the backup APIs are working, follow these steps:

### 1. Open Browser Console (F12)

### 2. Test get_detailed_status API

```javascript
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.get_detailed_status',
    args: { job_id: 'test-job-id' },
    callback: (r) => {
        console.log('✓ API call succeeded');
        console.log('Response:', r);
    },
    error: (r) => {
        console.error('✗ API call failed');
        console.error('Error:', r);
    }
});
```

### 3. Test start_backup_job API

```javascript
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.start_backup_job',
    args: {
        doctypes: JSON.stringify(['User']),
        export_format: 'sql',
        include_files: false,
        site_components: null
    },
    callback: (r) => {
        console.log('✓ Backup job started');
        console.log('Job ID:', r.message.job_id);

        // Save job ID for monitoring
        window.test_job_id = r.message.job_id;
    },
    error: (r) => {
        console.error('✗ Failed to start backup');
        console.error('Error:', r);
    }
});
```

### 4. Monitor the backup job

```javascript
// Use the job ID from step 3
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.get_detailed_status',
    args: { job_id: window.test_job_id },
    callback: (r) => {
        console.log('Status:', r.message.job_data.status);
        console.log('Progress:', r.message.job_data.progress);
    }
});
```

### 5. Check worker logs

```bash
tail -f /home/caratred/frappev15/frappe-bench/logs/worker.log | grep -i "backup\|data_tool"
```

## What to Look For

### If APIs are working correctly:
- get_detailed_status should return `{success: false, error: 'Job not found'}` for invalid job_id
- start_backup_job should return `{job_id: '...', status: 'queued'}`
- Worker log should show the backup job executing

### If APIs are failing:
- Check for Python import errors in web.error.log
- Check if cache is cleared: `bench --site data_tool.localhost clear-cache`
- Check if @frappe.whitelist() decorators are present
