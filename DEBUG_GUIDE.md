# Debugging Guide: Backup Creation Failed

## Current Issue

**Symptom:** "Failed - Unknown server error" when downloading backup
**Filename:** `partial_backup_20260309_134658.zip`
**Root Cause:** Backup file was never created - the error is during backup CREATION, not download

## Evidence

1. File doesn't exist in any backup directory
2. No recent backup files created at timestamp 134658
3. `.zip` extension suggests JSON format (not SQL)
4. No error logs in bench.log or worker.log

## Debugging Steps

### Step 1: Check Browser Console

**IMPORTANT:** Open browser DevTools (F12) → Console tab

When you click "Create Backup", look for:
```
Error messages
Network request failures
JavaScript exceptions
```

Take note of any errors shown.

### Step 2: Check Format Selected

**Question:** What format did you select?
- [ ] JSON
- [ ] SQL
- [ ] CSV

**Note:** The fast optimization only applies to SQL format!

### Step 3: Check Worker Status

```bash
# Check if workers are running
ps aux | grep "bench worker"

# Should show:
# worker --queue long,default,short
# worker --queue short,default
# schedule

# If NOT running, workers may have crashed
```

### Step 4: Check Real-time Logs

```bash
# Terminal 1: Start bench with verbose logging
cd /home/caratred/frappev15/frappe-bench
bench start

# Terminal 2: Watch all logs
tail -f logs/*.log | grep -i "backup\|error\|traceback"
```

Then create a backup and watch for errors in real-time.

### Step 5: Test Simple Backup

Try creating a minimal backup:
1. Select ONLY 1-2 small doctypes (like "User", "Role")
2. Choose **SQL** format (to use fast method)
3. NO transformations
4. NO site components
5. Click "Create Backup"

Watch logs for:
```
Using FAST SQL backup method (mysqldump-based)
Starting FAST SQL backup...
```

### Step 6: Check Database Connection

```bash
# Test database connection
bench --site data_tool.localhost mariadb -e "SELECT 1"

# Should output: 1

# If error, database may be down or credentials wrong
```

## Common Issues & Solutions

### Issue 1: Workers Not Running

**Symptom:** Backup job never starts
**Solution:**
```bash
# Stop bench
Ctrl+C

# Start again
bench start
```

### Issue 2: Database Connection Error

**Symptom:** "Access denied" or connection errors
**Check:** `sites/data_tool.localhost/site_config.json`
```json
{
  "db_name": "...",
  "db_password": "..."
}
```

**Solution:** Restart MariaDB
```bash
sudo systemctl restart mariadb
bench start
```

### Issue 3: JSON Format + Large Dataset

**Symptom:** Timeout or memory error with JSON backups
**Reason:** JSON format is slower, uses more memory
**Solution:** Use **SQL** format instead for large backups

### Issue 4: Permission Error

**Symptom:** Cannot write to backup directory
**Check:**
```bash
ls -ld sites/data_tool.localhost/private/files/partial_backups/
# Should be owned by your user, writable

# If not:
mkdir -p sites/data_tool.localhost/private/files/partial_backups/
chmod 755 sites/data_tool.localhost/private/files/partial_backups/
```

### Issue 5: Transformation Syntax Error

**Symptom:** Backup fails when transformations are added
**Solution:** Test without transformations first

## Quick Test Script

Save this as `test_backup.py`:

```python
import frappe

frappe.init(site='data_tool.localhost')
frappe.connect()

# Test fast backup function
from data_tools.data_tools.page.partial_backup.partial_backup import create_sql_backup_fast

try:
    result = create_sql_backup_fast(
        doctypes=['User'],  # Small doctype
        include_files=False,
        job_id='test-001',
        field_transformations=None,
        table_transformations=None
    )
    print("✓ Backup created successfully!")
    print(f"  File: {result['filename']}")
    print(f"  Path: {result['file_path']}")
    print(f"  Size: {result['file_size_mb']:.2f} MB")
except Exception as e:
    print(f"✗ Error: {e}")
    import traceback
    traceback.print_exc()
```

Run:
```bash
bench --site data_tool.localhost console < test_backup.py
```

## Expected Behavior

### SQL Format Backup (Fast Method)

**Logs:**
```
Using FAST SQL backup method (mysqldump-based)
Starting FAST SQL backup for X doctypes using Frappe BackupGenerator
Step 1/3: Running mysqldump on X tables (fast)...
Base backup created at: /path/to/backup.sql.gz
Step 2/3: Applying transformations... (if any)
Step 3/3: Finalizing backup...
Moved backup to final location: /path/to/partial_backups/{job_id}_partial_backup_xxx.sql.gz
Fast SQL backup completed: X.XX MB, XXXX total records
```

**File created:**
```
sites/data_tool.localhost/private/files/partial_backups/{job_id}_partial_backup_{timestamp}.sql.gz
```

### JSON Format Backup (Old Method)

**Logs:**
```
Processing DocType X (1/10)...
Exporting records...
Creating ZIP archive...
```

**File created:**
```
sites/data_tool.localhost/private/files/partial_backups/{job_id}_partial_backup_{timestamp}.zip
```

## Next Steps Based on Findings

### If workers are crashed:
→ Restart bench

### If database error:
→ Check site_config.json credentials
→ Restart MariaDB

### If JSON format slow/failing:
→ Switch to SQL format
→ Use fast method

### If transformation error:
→ Test without transformations
→ Check transformation syntax

### If permission error:
→ Fix directory permissions
→ Check disk space

### If still failing:
→ Share browser console errors
→ Share bench.log output
→ Share worker.log output

## Files to Check

1. **Browser Console** - JavaScript errors
2. **logs/bench.log** - Application logs
3. **logs/worker.log** - Background job logs
4. **sites/data_tool.localhost/private/files/partial_backups/** - Created files
5. **sites/data_tool.localhost/private/backups/** - Temp files

## Contact Info

If issue persists, provide:
1. Browser console screenshot/log
2. Output of `bench start` (errors shown)
3. Format selected (JSON/SQL/CSV)
4. Number of doctypes selected
5. Any transformations added?
