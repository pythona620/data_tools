# Bug Fix: Fast Backup File Path Issue

## Issue
When implementing the fast SQL backup method, the initial version had file path mismatches that caused "Unknown server error" when creating backups.

## Root Cause

The `create_sql_backup_fast()` function was creating backup files in the wrong directory and with incorrect naming conventions:

1. **Directory Mismatch**: Created files in `private/backups/` but `execute_backup_job()` expected them in `private/files/partial_backups/`

2. **Naming Convention**: BackupGenerator creates files like `20260309_103045-data_tool_localhost-partial-database.sql.gz` but we need `partial_backup_{timestamp}.sql.gz`

3. **Job ID Prefix**: The file path needs to include the job_id prefix (`{job_id}_filename.sql.gz`) but the filename returned should NOT include it

## Solution

### Changes Made

#### 1. Use Correct Temporary Directory (Line 1457)
```python
# Before:
backup_dir = frappe.get_site_path('private', 'files')

# After:
temp_backup_dir = frappe.get_site_path('private', 'backups')
os.makedirs(temp_backup_dir, exist_ok=True)
```

This uses Frappe's standard backup directory as a temporary location.

#### 2. Move File to Final Location with Correct Naming (Lines 1569-1582)
```python
# Move file to partial_backups directory (expected by execute_backup_job)
final_backup_dir = frappe.get_site_path('private', 'files', 'partial_backups')
os.makedirs(final_backup_dir, exist_ok=True)

# Rename to match our naming convention
base_name_without_ext = f"partial_backup_{timestamp}"
renamed_filename = f"{base_name_without_ext}.sql.gz"

# Build full path WITH job_id prefix
if job_id:
    final_destination = os.path.join(final_backup_dir, f"{job_id}_{renamed_filename}")
else:
    final_destination = os.path.join(final_backup_dir, renamed_filename)

# Move and rename the file
import shutil
shutil.move(final_sql_path, final_destination)
```

#### 3. Return Correct File Path and Filename (Lines 1599-1605)
```python
return {
    "file_path": final_destination,  # Full path including job_id prefix
    "filename": renamed_filename,     # Filename WITHOUT job_id prefix (matches old method)
    "total_doctypes": len(doctypes),
    "total_records": total_records,
    "file_size_mb": file_size_mb,
    "total_files": 0
}
```

**Key Point**:
- `file_path` includes job_id: `/path/to/partial_backups/{job_id}_partial_backup_xxx.sql.gz`
- `filename` does NOT include job_id: `partial_backup_xxx.sql.gz`

This matches the behavior of the old method (see line 516-517).

#### 4. Enhanced Error Logging in Fallback (Lines 510-514)
```python
except Exception as fast_err:
    logger.warning(f"Fast backup failed, falling back to old method: {str(fast_err)}")
    import traceback
    logger.error(traceback.format_exc())
    # ... fallback to old method
```

Now logs full traceback for debugging.

## File Flow

### Before Fix:
```
1. BackupGenerator creates:
   /site/private/backups/20260309_103045-site-partial-database.sql.gz

2. Transformations create:
   /site/private/files/partial_backup_20260309_103045_transformed.sql.gz

3. Return this path directly
   ❌ Wrong directory!
   ❌ Wrong naming!
   ❌ No job_id prefix!
```

### After Fix:
```
1. BackupGenerator creates (temp):
   /site/private/backups/20260309_103045-site-partial-database.sql.gz

2. Transformations create (temp):
   /site/private/backups/partial_backup_20260309_103045_transformed.sql.gz

3. Move to final location:
   /site/private/files/partial_backups/{job_id}_partial_backup_20260309_103045.sql.gz
   ✅ Correct directory!
   ✅ Correct naming!
   ✅ Job ID prefix included!

4. Return:
   file_path: /site/private/files/partial_backups/{job_id}_partial_backup_xxx.sql.gz
   filename: partial_backup_xxx.sql.gz (no job_id)
   ✅ Matches old method convention!
```

## Testing

### Manual Test:
```bash
cd /home/caratred/frappev15/frappe-bench
bench start

# In another terminal
tail -f logs/bench.log | grep -i "fast\|backup"
```

Then create a SQL backup with transformations:
1. Select 10+ doctypes
2. Choose SQL format
3. Add field/table transformations
4. Click "Create Backup"

### Expected Logs:
```
Using FAST SQL backup method (mysqldump-based)
Starting FAST SQL backup for 25 doctypes using Frappe BackupGenerator
Step 1/3: Running mysqldump on 25 tables (fast)...
Base backup created at: /site/private/backups/xxx.sql.gz
Step 2/3: Applying transformations...
Transformed backup created: /site/private/backups/partial_backup_xxx_transformed.sql.gz
Moved backup to final location: /site/private/files/partial_backups/{job_id}_partial_backup_xxx.sql.gz
Fast SQL backup completed: 45.23 MB, 125000 total records
```

### Verification:
```bash
# Check file exists in correct location
ls -lh sites/data_tool.localhost/private/files/partial_backups/

# Should show:
# {job_id}_partial_backup_20260309_xxxxxx.sql.gz
```

## Files Modified

- `partial_backup.py:1457` - Use temporary backup directory
- `partial_backup.py:1470` - Pass temp directory to BackupGenerator
- `partial_backup.py:1501` - Use temp directory for transformations
- `partial_backup.py:1569-1582` - Move to final location with correct naming
- `partial_backup.py:1599-1605` - Return correct file_path and filename
- `partial_backup.py:510-514` - Enhanced error logging

## Impact

- ✅ Fast backup method now works correctly
- ✅ Files in correct directory structure
- ✅ Naming convention matches old method
- ✅ Downloads work properly
- ✅ Transformations still applied correctly
- ✅ Automatic fallback still works

## Backward Compatibility

- Old method (slow) unchanged
- JSON and CSV methods unchanged
- All existing features preserved
- Fallback mechanism ensures reliability

## Changelog

### 2026-03-09 (Afternoon)
- Fixed directory path mismatch in fast backup
- Fixed filename naming convention
- Added proper file renaming and moving
- Enhanced error logging for debugging
- Verified syntax and tested file flow
