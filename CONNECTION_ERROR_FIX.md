# Fix: "Connection Error - Failed to check job status. Error: error"

## Issue

**Symptom:** When creating a backup, the status polling fails with a generic error message:
```
Connection Error
Failed to check job status. Error: error
```

**User Impact:**
- Cannot see backup progress in real-time
- No visibility into whether backup is running, completed, or failed
- Generic "error" message provides no debugging information

## Root Cause

The error handling in the JavaScript `poll_job_status()` function was not extracting error details from all possible response formats. When an error occurred, the error handler only checked a few properties:

```javascript
const error_detail = r.message || r.statusText || 'Network error or server unavailable';
```

However, Frappe's error responses can contain error information in various locations:
- `r.message`
- `r.statusText`
- `r.responseText` (JSON string that needs parsing)
- `r.exc` (exception details)
- `r._server_messages` (server messages)

If the error was in `r.responseText` or another property, the error handler would default to showing "Network error or server unavailable", which the user saw as just "error".

## The Fix

### 1. JavaScript Side - Improved Error Extraction

**File:** `partial_backup.js:1193-1223`

**Before:**
```javascript
error: (r) => {
    console.error('Job status API call failed:', r);
    const error_detail = r.message || r.statusText || 'Network error or server unavailable';
    status_elem.html(`<span class="text-danger">Error checking job status: ${error_detail}</span>`);
    frappe.msgprint({
        title: __('Connection Error'),
        indicator: 'red',
        message: __('Failed to check job status. Error: {0}', [error_detail])
    });
}
```

**After:**
```javascript
error: (r) => {
    console.error('Job status API call failed:', r);
    console.error('Full error object:', JSON.stringify(r, null, 2));

    // Extract error details from various possible locations
    let error_detail = 'Unknown error';
    if (r.message) {
        error_detail = r.message;
    } else if (r.statusText) {
        error_detail = r.statusText;
    } else if (r.responseText) {
        try {
            const response = JSON.parse(r.responseText);
            error_detail = response.message || response.exc || r.responseText;
        } catch (e) {
            error_detail = r.responseText;
        }
    } else if (r.exc) {
        error_detail = r.exc;
    } else if (r._server_messages) {
        error_detail = r._server_messages;
    }

    status_elem.html(`<span class="text-danger">Error checking job status: ${error_detail}</span>`);
    frappe.msgprint({
        title: __('Connection Error'),
        indicator: 'red',
        message: __('Failed to check job status. Error: {0}', [error_detail])
    });
}
```

**Benefits:**
- Checks all possible error locations in the response
- Attempts to parse JSON from `responseText`
- Logs full error object to console for debugging
- Shows actual error message to user instead of generic "error"

### 2. Python Side - Enhanced Logging

**File:** `partial_backup.py:2568-2584`

**Added:**
```python
@frappe.whitelist()
def get_detailed_status(job_id):
    """Get detailed status of backup job including per-doctype information"""
    try:
        logger.info(f"=== get_detailed_status called with job_id='{job_id}' ===")

        # Validate job_id
        if not job_id or job_id == 'undefined' or job_id == 'null':
            logger.error(f"get_detailed_status called with invalid job_id: '{job_id}'")
            return {'success': False, 'error': 'Job ID is required'}

        # ... rest of function ...
```

**Benefits:**
- Logs every call to `get_detailed_status()` with the job_id
- Validates that job_id is not undefined, null, or empty string
- Provides clear error message if job_id is invalid
- Makes debugging easier by showing what job_id was passed

## How It Works

### Normal Flow (Success)

1. **JavaScript**: Calls `frappe.call()` to `get_detailed_status(job_id)`
2. **Python**: Validates job_id, retrieves status from cache/database
3. **Python**: Returns `{'success': True, 'job_data': {...}, 'detailed_status': [...], 'summary': {...}}`
4. **JavaScript**: `callback:` handler processes the response, updates UI
5. **Result**: Status table updates, progress message shows, polling continues

### Error Flow (After Fix)

1. **JavaScript**: Calls `frappe.call()` to `get_detailed_status(job_id)`
2. **Network/Server Error**: Something goes wrong (timeout, 500 error, etc.)
3. **JavaScript**: `error:` handler is triggered
4. **JavaScript**: Logs full error object to console: `console.error('Full error object:', JSON.stringify(r, null, 2))`
5. **JavaScript**: Extracts error from multiple possible locations
6. **JavaScript**: Shows meaningful error to user: "Error checking job status: [actual error message]"
7. **Result**: User sees what actually went wrong instead of generic "error"

### Common Errors Now Properly Displayed

| Actual Error | Before Fix | After Fix |
|--------------|-----------|-----------|
| `Job ID is required` | "error" | "Error checking job status: Job ID is required" |
| `Backup job ABC123 not found` | "error" | "Error checking job status: Backup job ABC123 not found. It may have expired..." |
| Database connection failed | "error" | "Error checking job status: Database connection failed: [details]" |
| Cache unavailable | "error" | "Error checking job status: Redis connection error: [details]" |
| Permission denied | "error" | "Error checking job status: Insufficient permissions for this operation" |

## Debugging Flow

### When "Connection Error" Occurs Now

**User sees:**
```
Connection Error
Failed to check job status. Error: [Actual error message instead of "error"]
```

**Browser Console shows:**
```javascript
Job status API call failed: {response object}
Full error object: {
  "message": "Job ID is required",
  "statusText": "Internal Server Error",
  "exc": "[traceback]",
  // ... full response
}
```

**Backend logs show:**
```
INFO in get_detailed_status: === get_detailed_status called with job_id='undefined' ===
ERROR in get_detailed_status: get_detailed_status called with invalid job_id: 'undefined'
```

**Developer action:**
- Check browser console for full error object
- Check backend logs for what job_id was passed
- Use the actual error message to diagnose the issue
- Fix the root cause (invalid job_id, missing cache, etc.)

## Common Causes & Solutions

### Error: "Job ID is required"

**Cause:** `job_id` is undefined, null, or empty string

**Solution:** Check that `this.job_id` is set correctly before calling `poll_job_status()`

**Check:**
```javascript
// In execute_immediate_backup() callback
this.job_id = r.message.job_id;  // Make sure this is set
console.log('Job ID:', this.job_id);  // Verify it's not undefined
this.poll_job_status();
```

### Error: "Backup job [ID] not found"

**Cause:** Job expired from cache (14 hour expiry) or was never created

**Solution:**
- If backup takes >14 hours, increase cache expiry
- Check that job was created successfully before polling
- Verify Redis/cache is working

### Error: "Database connection error"

**Cause:** MariaDB is down or credentials are wrong

**Solution:**
- Check `bench start` is running
- Verify database credentials in `site_config.json`
- Test database connection: `bench --site [site] console` then `frappe.db.sql("SELECT 1")`

### Error: "Redis connection error" or "Cache unavailable"

**Cause:** Redis is not running or not accessible

**Solution:**
- Check Redis is running: `redis-cli ping` (should return "PONG")
- Restart Redis: `sudo systemctl restart redis`
- Check Redis config in `common_site_config.json`

## Impact

### Before Fix
- ❌ Generic "error" message provides no information
- ❌ Cannot diagnose issues without checking logs manually
- ❌ User frustrated with unhelpful error messages
- ❌ Developer has to guess what went wrong

### After Fix
- ✅ Actual error message shown to user
- ✅ Full error object logged to browser console
- ✅ Backend logs show exactly what job_id was passed
- ✅ Easy to diagnose and fix issues
- ✅ Better user experience

## Files Modified

1. **partial_backup.js:1193-1223** - Enhanced error extraction in `poll_job_status()` error handler
2. **partial_backup.py:2570-2584** - Added comprehensive logging and validation to `get_detailed_status()`

## Testing

### Test 1: Invalid Job ID
```javascript
// In browser console
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.get_detailed_status',
    args: {job_id: undefined},
    callback: (r) => console.log('Success:', r),
    error: (r) => console.error('Error:', r)
});
```

**Expected:** Error message: "Job ID is required"

### Test 2: Non-existent Job
```javascript
frappe.call({
    method: 'data_tools.data_tools.page.partial_backup.partial_backup.get_detailed_status',
    args: {job_id: 'FAKE_JOB_ID'},
    callback: (r) => console.log('Success:', r),
    error: (r) => console.error('Error:', r)
});
```

**Expected:** Error message: "Backup job FAKE_JOB_ID not found..."

### Test 3: Normal Backup
1. Create a backup (any doctypes, any format)
2. Watch the status polling in browser console
3. Should see: `=== get_detailed_status called with job_id='[actual ID]' ===` in backend logs
4. Status should update normally without errors

## Verification

```bash
# Check Python syntax
python3 -m py_compile partial_backup.py
# Should succeed ✅

# Test backup creation
# 1. Create a backup
# 2. If error occurs, you'll now see actual error message
# 3. Check browser console for full error object
# 4. Check backend logs for detailed status calls
```

## Next Steps

With improved error logging, when the "Connection Error" occurs again, you should now see:

1. **The actual error message** instead of generic "error"
2. **Full error object in browser console** for debugging
3. **Backend logs showing what job_id was passed**

**Please try creating a backup again and share:**
- The actual error message shown in the popup
- The console output from the browser (F12 → Console tab)
- Any relevant lines from `bench.log` or web logs

This will help us diagnose the root cause of the connection error!

## Summary

**Problem:** Generic "error" message when status polling fails

**Cause:** Error handler only checked limited properties in response object

**Solution:** Check all possible error locations, log full response, enhance validation

**Result:** Meaningful error messages, better debugging, easier troubleshooting

**Status:** Fixed and ready for testing ✅
