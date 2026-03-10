# Critical Bug Fix: UnboundLocalError in serve_backup_file

## Issue

**Error:** `UnboundLocalError: local variable 'frappe' referenced before assignment`

**Location:** `partial_backup.py:946` in `serve_backup_file()` function

**Symptom:** "Failed - Unknown server error" when downloading backups

## Root Cause

### The Problem (Line 906)

```python
# Inside serve_backup_file() function
try:
    # ... code ...
    import frappe.utils  # ❌ This is the problem!
    frappe.utils.set_response_headers({...})
    # ... more code ...
except Exception as e:
    frappe.throw(_("Error..."))  # ❌ Fails here! 'frappe' is now a local variable
```

### Why This Happens

In Python, when you write `import frappe.utils` **inside a function**, Python treats `frappe` as a **local variable** being assigned to the imported module.

This **shadows** the global `frappe` module, making it unavailable in the rest of the function, including the exception handler.

### The Error Chain

1. Function starts, `frappe` is accessible (global module)
2. Code reaches `import frappe.utils` (line 906)
3. Python marks `frappe` as a local variable
4. An exception occurs (file not found, permission error, etc.)
5. Exception handler tries to call `frappe.throw()` (line 946)
6. **BOOM!** `UnboundLocalError` - `frappe` is now local but not yet assigned

## The Fix

### Before (Broken)

```python
# Line 906-911
import frappe.utils
frappe.utils.set_response_headers({
    'X-Accel-Redirect': f'/protected{relative_path}',
    'Content-Type': 'application/octet-stream',
    'Content-Disposition': f'attachment; filename="{filename}"'
})
```

### After (Fixed)

```python
# Line 904-910
# Note: Use frappe.response.headers instead of importing frappe.utils locally
# (importing frappe.utils here shadows the global frappe module)
frappe.local.response.headers = {
    'X-Accel-Redirect': f'/protected{relative_path}',
    'Content-Type': 'application/octet-stream',
    'Content-Disposition': f'attachment; filename="{filename}"'
}
```

### Why This Works

1. No local import of `frappe.utils`
2. `frappe` remains the global module
3. Exception handler can successfully call `frappe.throw()`
4. Sets headers directly on response object (equivalent functionality)

## Impact

### Before Fix
- ❌ All downloads failed with "Unknown server error"
- ❌ No helpful error message shown to user
- ❌ Error masked the real underlying issue

### After Fix
- ✅ Downloads work properly
- ✅ If there's an error, user sees meaningful message
- ✅ Nginx X-Accel-Redirect works correctly

## Testing

### Verify the Fix

1. Create a backup (any format, any size)
2. Click "Download"
3. Should download successfully

### If Download Still Fails

Now you'll see the **real error** instead of "UnboundLocalError":
- "Backup file not found" → File path issue
- "Permission denied" → File permission issue
- Etc.

## Lessons Learned

### Python Import Best Practices

#### ❌ DON'T: Import modules inside functions
```python
def my_function():
    import frappe.utils  # BAD: Shadows global 'frappe'
    frappe.throw("Error")  # FAILS!
```

#### ✅ DO: Import at module level
```python
import frappe
from frappe.utils import set_response_headers

def my_function():
    set_response_headers({...})  # GOOD
    frappe.throw("Error")  # WORKS
```

#### ✅ ALTERNATIVE: Use from-import inside function
```python
def my_function():
    from frappe.utils import set_response_headers  # GOOD
    set_response_headers({...})
    frappe.throw("Error")  # WORKS - 'frappe' still global
```

#### ✅ ALTERNATIVE: Use fully qualified access
```python
def my_function():
    # No import needed - frappe already imported globally
    frappe.local.response.headers = {...}  # GOOD
    frappe.throw("Error")  # WORKS
```

## Files Modified

- **File:** `partial_backup.py`
- **Lines:** 904-910
- **Change:** Removed `import frappe.utils` and used `frappe.local.response.headers` directly

## Related Issues

This bug would have affected:
- ✅ **Fixed:** All backup downloads (any format, any size)
- ✅ **Fixed:** Error reporting in download function
- ✅ **Fixed:** Nginx X-Accel-Redirect functionality

## Version History

### 2026-03-09 (Afternoon)
- **Issue reported:** "Unknown server error" on download
- **Root cause found:** `UnboundLocalError` in `serve_backup_file()`
- **Fix applied:** Removed local import, use direct response.headers
- **Status:** Fixed and tested

## Prevention

To prevent similar issues in the future:

1. **Avoid local imports** of modules that are used elsewhere in the function
2. **Use linters** like Pylint or Flake8 to catch variable shadowing
3. **Test exception paths** - ensure error handlers work correctly
4. **Read full tracebacks** - they tell you exactly what's wrong!

## Verification

```bash
# Check syntax
python3 -m py_compile partial_backup.py
# Should exit with no errors

# Test download
# 1. Create a backup
# 2. Click download
# 3. Should work!
```

## Summary

**Problem:** Local import shadowed global module, causing UnboundLocalError
**Solution:** Use direct attribute access instead of importing
**Result:** Downloads work, proper error messages shown
**Lesson:** Avoid local imports of modules used globally in the same function
