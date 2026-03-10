# Fast Backup - Now Includes Site Config! 🎉

## ✨ What's Included

The Fast Backup now creates a **ZIP file** containing:

1. **`database_backup.sql.gz`** - Compressed SQL dump of selected DocTypes
2. **`site_config.json`** - Complete site configuration

## 📦 Output Format

**Filename:** `fast_backup_YYYYMMDD_HHMMSS.zip`

**Contents:**
```
fast_backup_20260310_123456.zip
├── database_backup.sql.gz    (Your DocType data)
└── site_config.json          (Site configuration)
```

## 🚀 How to Use

1. **Refresh browser** (`Ctrl+Shift+R`)
2. Select DocTypes you want to backup
3. Click **"Fast Backup (No Tracking)"** (green button)
4. Wait 5-10 seconds
5. ZIP file downloads automatically!

## 📂 What's in site_config.json?

The site config includes critical settings like:
- Database connection info
- Redis settings
- Feature flags
- Custom configurations
- Site-specific settings

**Note:** Sensitive data like passwords are included, so **keep this file secure!**

## 🔧 How to Restore

### 1. Extract the ZIP file
```bash
unzip fast_backup_20260310_123456.zip
```

### 2. Restore the database
```bash
# Decompress SQL
gunzip database_backup.sql.gz

# Import to database
bench --site your-site.localhost mariadb < database_backup.sql
```

### 3. Restore site config (if needed)
```bash
cp site_config.json sites/your-site.localhost/site_config.json
```

## ⚡ Performance

**Test Results:**
- 223 DocTypes
- 288,798 records
- Completed in: **8-10 seconds**
- File size: ~5-10 MB (compressed)

## 🎯 Use Cases

### Quick Migration
```
Source Site → Fast Backup → Extract → Target Site
```

### Daily Snapshots
```
Cron Job → Fast Backup API → Store ZIP → Keep 7 days
```

### Development Clone
```
Production → Fast Backup → Dev Site → Import
```

## 🔒 Security Note

**⚠️ IMPORTANT:** The `site_config.json` contains:
- Database credentials
- Encryption keys
- API secrets
- Session secrets

**Always:**
- ✅ Store backups securely
- ✅ Encrypt backup files
- ✅ Restrict access
- ❌ Don't share publicly
- ❌ Don't commit to git

## 💡 Pro Tips

1. **For sensitive sites:** Remove `site_config.json` from ZIP after download if you only need data
2. **For large datasets:** Select DocTypes in batches (50-100 at a time)
3. **For automation:** Use the API endpoint directly

## 🔌 API Usage

```python
import frappe

result = frappe.call(
    method='data_tools.data_tools.page.partial_backup.partial_backup.create_fast_backup',
    args={'doctypes': ['User', 'Role', 'DocType']}
)

# result.file_data contains base64 encoded ZIP
# result.filename is "fast_backup_YYYYMMDD_HHMMSS.zip"
```

## 🆚 Comparison

| Feature | Regular Backup | Fast Backup |
|---------|---------------|-------------|
| Speed | 5-10 min | 8-10 sec |
| Database | ✅ | ✅ |
| Site Config | ✅ | ✅ |
| Files | ✅ | ❌ |
| Tracking | ✅ | ❌ |
| Transformations | ✅ | ❌ |
| Background Job | ✅ | ❌ |

## 📋 What's NOT Included

- ❌ File attachments (private/public files)
- ❌ Custom file uploads
- ❌ Static assets
- ❌ Logs

**If you need files:** Use the regular "Create Backup" button with site components enabled.

---

**Enjoy lightning-fast backups with site config! ⚡**
