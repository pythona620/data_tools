# Manual Download Guide for Stuck Backups

If your backup shows as "Processing" but never completes or downloads, follow these steps:

## Step 1: Get the Job ID from Browser Console

1. Open Browser Developer Console (Press F12)
2. Go to the **Console** tab
3. Run this command to get your current job ID:
   ```javascript
   cur_frm.page.partial_backup.job_id
   ```
4. Copy the job ID (it looks like: `ebdb6abf-a16e-42d8-99f7-1dff54759cd6`)

## Step 2: Check Job Status

Run this in the console to check the job status:
```javascript
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.get_detailed_status',
    args: { job_id: 'PASTE_YOUR_JOB_ID_HERE' },
    callback: (r) => {
        console.log('Job Status:', r.message.job_data.status);
        console.log('Progress:', r.message.job_data.progress);
        console.log('File Path:', r.message.job_data.file_path);
        console.log('Full Response:', r.message);
    }
});
```

## Step 3: If Status is "completed", Manually Trigger Download

```javascript
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.download_backup',
    args: { job_id: 'PASTE_YOUR_JOB_ID_HERE' },
    callback: (r) => {
        console.log('Download Response:', r);
        if (r.message && r.message.success) {
            if (r.message.use_url) {
                // Large file - use URL
                window.open(r.message.download_url, '_blank');
            } else {
                // Small file - use base64
                const binary = atob(r.message.file_data);
                const array = new Uint8Array(binary.length);
                for (let i = 0; i < binary.length; i++) {
                    array[i] = binary.charCodeAt(i);
                }
                const blob = new Blob([array], { type: 'application/octet-stream' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = r.message.filename;
                a.click();
            }
        }
    }
});
```

## Step 4: Cancel Stuck Backup

If the backup is truly stuck and won't complete:

1. Refresh the browser page to stop polling
2. Start a NEW backup (the old one will remain in cache for 14 hours)

## Step 5: Check for Errors

Run this to check for recent errors:
```bash
bench --site data_tool.localhost mariadb -e "SELECT name, creation, error FROM \`tabError Log\` ORDER BY creation DESC LIMIT 5;"
```

## Common Issues

### Issue: Job shows "running" but never completes
**Solution**: The worker may have crashed. Check:
```bash
tail -100 /home/caratred/frappev15/frappe-bench/logs/worker.error.log
```

### Issue: Download fails with "Job not found"
**Solution**: The cache expired. The backup file is still on disk at:
```
/home/caratred/frappev15/frappe-bench/sites/data_tool.localhost/private/files/partial_backups/
```

You can manually download it from the server.
