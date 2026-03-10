# Error Logging Improvements

## Issue
"Error starting backup. Please check the error log." message shown, but no actual error details visible.

## Root Cause
1. Python side: No try-except wrapper around `start_backup_job()` function
2. JavaScript side: Generic error handler that didn't show actual error message

## Solution

### 1. Python Side - Added Try-Except Block

**File:** `partial_backup.py:386-475`

**Added:**
```python
@frappe.whitelist()
def start_backup_job(...):
    try:
        logger.info(f"start_backup_job called with doctypes={doctypes}, format={export_format}")

        # ... existing code (properly indented) ...

        logger.info(f"Enqueueing backup job {job_id} to 'long' queue")
        enqueue(...)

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
```

**Benefits:**
- Catches all errors during job creation
- Logs full traceback for debugging
- Saves error to Error Log doctype
- Throws meaningful error to frontend

### 2. JavaScript Side - Improved Error Handler

**File:** `partial_backup.js:1100-1111`

**Before:**
```javascript
error: () => {
    status_elem.html('<span class="text-danger">Error starting backup job</span>');
    frappe.msgprint(__('Error starting backup. Please check the error log.'));
}
```

**After:**
```javascript
error: (r) => {
    console.error('Backup start error:', r);
    const error_msg = r.message || r._server_messages || r.exc || 'Unknown error';
    status_elem.html('<span class="text-danger">Error starting backup job</span>');

    // Show detailed error in popup
    frappe.msgprint({
        title: __('Error Starting Backup'),
        indicator: 'red',
        message: __('Error: {0}', [error_msg])
    });
}
```

**Benefits:**
- Logs error to browser console for debugging
- Extracts actual error message from response
- Shows detailed error to user in popup
- Better user experience

## Impact

### Before
- Generic "Error starting backup" message
- No details about what went wrong
- Hard to debug issues
- User frustrated, no actionable information

### After
- Specific error message shown
- Full traceback in logs
- Error saved to Error Log
- Browser console has details
- User can see what went wrong

## Testing

### Test 1: Invalid DocType
1. Manually trigger backup with invalid doctype
2. Should show: "DocType 'InvalidName' does not exist"

### Test 2: Database Connection Error
1. Stop MariaDB
2. Try to create backup
3. Should show: "Database connection failed"

### Test 3: Permission Error
1. Remove write permission on backup directory
2. Try to create backup
3. Should show: "Permission denied"

### Test 4: Worker Not Running
1. Stop bench
2. Try to create backup
3. Should show: "Background workers not available"

## Debugging Flow

### When Error Occurs

**User sees:**
```
Error Starting Backup
Error: [Actual error message]
```

**Backend logs (bench.log):**
```
ERROR in start_backup_job: [Error message]
Traceback (most recent call last):
  File "...", line X, in start_backup_job
    ...
[Full Python traceback]
```

**Browser Console:**
```
Backup start error: {response object with error details}
```

**Error Log Doctype:**
```
Title: Backup Start Error
Error: Backup job start failed: [Error message]
```

## Common Errors & Solutions

### Error: "Please select at least one DocType or site component"
**Cause:** No doctypes or site components selected
**Solution:** Select at least one doctype before clicking Create Backup

### Error: "DocType '[name]' does not exist"
**Cause:** Selected doctype was deleted or doesn't exist
**Solution:** Refresh page and select valid doctypes

### Error: "Queue not found: long"
**Cause:** Workers not running
**Solution:** Make sure `bench start` is running

### Error: "Database connection error"
**Cause:** MariaDB is down or credentials wrong
**Solution:** Check `site_config.json` and restart MariaDB

### Error: "Permission denied"
**Cause:** Cannot write to backup directory
**Solution:** Fix directory permissions

## Files Modified

1. **partial_backup.py:386-475** - Added try-except wrapper to `start_backup_job()`
2. **partial_backup.js:1100-1111** - Improved error handler in `execute_immediate_backup()`

## Verification

```bash
# Check syntax
python3 -m py_compile partial_backup.py
# Should succeed

# Test backup creation
# Now when errors occur, you'll see:
# 1. Detailed error message in UI
# 2. Full traceback in logs
# 3. Error saved to Error Log
```

## Next Steps

With improved error logging, you should now be able to:
1. See what error is actually occurring
2. Use the error message to diagnose the issue
3. Check logs for full details
4. Get actionable information to fix the problem

**Please try creating a backup again and share the actual error message that appears!**
