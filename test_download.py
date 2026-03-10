#!/usr/bin/env python3
"""
Test script to verify the download_backup endpoint is whitelisted and working
"""
import frappe
from frappe.utils.response import build_response

def test_download_endpoint():
    """Test if download_backup is properly whitelisted"""

    # Initialize Frappe
    frappe.init(site='data_tool.localhost')
    frappe.connect()

    try:
        # Check if the function is whitelisted
        from data_tools.data_tools.page.partial_backup import partial_backup

        # Get the function
        download_func = getattr(partial_backup, 'download_backup', None)

        if download_func is None:
            print("❌ FAILED: download_backup function not found")
            return False

        # Check if it has the whitelist attribute
        is_whitelisted = getattr(download_func, 'whitelisted', False)

        if is_whitelisted:
            print("✅ SUCCESS: download_backup is properly whitelisted")
            print(f"   Function: {download_func}")
            print(f"   Whitelisted: {is_whitelisted}")
            return True
        else:
            print("❌ FAILED: download_backup is NOT whitelisted")
            print(f"   Function: {download_func}")
            print(f"   Whitelisted attribute: {is_whitelisted}")
            return False

    except Exception as e:
        print(f"❌ ERROR: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        frappe.destroy()

if __name__ == '__main__':
    result = test_download_endpoint()
    exit(0 if result else 1)
