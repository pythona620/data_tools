# Alternative Backup Solution - Use Bench Commands

Since the custom backup tool has enqueue issues, use Frappe's built-in backup commands instead.

## Option 1: Full Site Backup (Recommended)

### Create a full backup:
```bash
cd /home/caratred/frappev15/frappe-bench
bench --site data_tool.localhost backup --with-files
```

**Output location:**
```
sites/data_tool.localhost/private/backups/
```

**Files created:**
- `YYYYMMDD_HHMMSS-data_tool_localhost-database.sql.gz` - Database
- `YYYYMMDD_HHMMSS-data_tool_localhost-files.tar` - Files
- `YYYYMMDD_HHMMSS-data_tool_localhost-private-files.tar` - Private files
- `YYYYMMDD_HHMMSS-data_tool_localhost-site_config_backup.json` - Site config

### Download the files:
```bash
# List backups
ls -lh sites/data_tool.localhost/private/backups/

# Copy to a download location
cp sites/data_tool.localhost/private/backups/20260310*.sql.gz ~/backup_download/
```

## Option 2: Database Only Backup

```bash
bench --site data_tool.localhost backup
```

This creates only the database backup (much smaller).

## Option 3: Selective Table Backup (What you wanted)

Use `mysqldump` directly to backup specific tables:

```bash
# Get database credentials
bench --site data_tool.localhost mariadb

# In MySQL prompt, note the database name, then exit
exit

# Use mysqldump for specific tables
cd /home/caratred/frappev15/frappe-bench
DB_NAME="_9c72cb7c0e33bd14"  # Replace with your actual DB name from above

mysqldump \
  --single-transaction \
  --quick \
  --lock-tables=false \
  $DB_NAME \
  tabUser tabRole tabDocType \
  | gzip > ~/partial_backup_$(date +%Y%m%d_%H%M%S).sql.gz
```

**Replace `tabUser tabRole tabDocType` with your desired tables.**

## Option 4: Export Specific DocTypes as JSON

```bash
bench --site data_tool.localhost export-json "User,Role,DocType" ~/backup.json
```

## Restore Commands

### Restore full backup:
```bash
bench --site data_tool.localhost restore \
  sites/data_tool.localhost/private/backups/20260310_HHMMSS-data_tool_localhost-database.sql.gz \
  --with-private-files sites/data_tool.localhost/private/backups/20260310_HHMMSS-data_tool_localhost-private-files.tar \
  --with-public-files sites/data_tool.localhost/private/backups/20260310_HHMMSS-data_tool_localhost-files.tar
```

### Restore database only:
```bash
bench --site data_tool.localhost restore \
  sites/data_tool.localhost/private/backups/20260310_HHMMSS-data_tool_localhost-database.sql.gz
```

## Why This Works

1. **No Python code issues** - Uses Frappe's tested backup commands
2. **No enqueue problems** - Runs synchronously in the terminal
3. **No download issues** - Files are directly on disk
4. **Battle-tested** - These commands are used by thousands of Frappe sites

## Get Your Backup Now

Run this single command:
```bash
cd /home/caratred/frappev15/frappe-bench && \
bench --site data_tool.localhost backup --with-files && \
echo "✓ Backup completed!" && \
ls -lh sites/data_tool.localhost/private/backups/ | tail -5
```

Then download the files using SCP, SFTP, or copy them to a web-accessible location.
