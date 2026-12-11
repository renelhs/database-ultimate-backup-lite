# Database Ultimate Backup Lite for Odoo 19.0

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Odoo Version](https://img.shields.io/badge/Odoo-19.0-brightgreen.svg)](https://www.odoo.com)
[![Price](https://img.shields.io/badge/Price-Free-green.svg)]()

A free, reliable database backup solution for Odoo 19.0 with **local and SFTP remote storage**, automated scheduling, retention policies, and comprehensive monitoring.

## Features

### Core Capabilities
- **Local Storage**: Store backups on local filesystem or network-mounted drives
- **SFTP Remote Storage**: Securely transfer backups to remote servers via SSH/SFTP
- **Backup Formats**: ZIP archives with or without filestore, or PostgreSQL custom dumps
- **Integrity Verification**: ZIP CRC checks, nonempty SQL validation, complete PostgreSQL archive parsing, and a recorded SHA-256 checksum
- **Flexible Scheduling**: Manual and scheduled requests are queued for a dedicated backup worker

### Advanced Management
- **Retention Policies**: Keep last N backups or retain for N days
- **Automated Cleanup**: Automatic removal of old backups based on retention policy
- **Job Monitoring**: Track backup history, status, duration, and file sizes
- **Email Notifications**: Get notified on backup success/failure
- **Success Rate Tracking**: Monitor backup reliability over time

### Local Storage Provider
- Store backups on local filesystem or network-mounted drives
- Disk space checking and monitoring
- Integrity verification
- Organized directory structure with date-based folders

### SFTP Storage Provider
- High-performance transfers powered by AsyncSSH
- Password-based authentication
- Automatic remote directory creation
- Upload verification (file size check)
- Configurable connection and transfer timeouts
- Remote disk space monitoring

### Security
- Two-tier access control (User and Administrator)
- Granular model-level permissions
- System user for automated operations
- Administrator-only access to SFTP passwords and transfer operations
- Neutralized copies (`odoo-bin neutralize`, or a restore or duplication with **Neutralize**) drop the SFTP password
- Local paths confined to the configured storage directory; verified uploads are published atomically with private file permissions

Credentials are protected by Odoo access permissions; the module does not encrypt them in the database. ZIP/dump validation and checksums detect archive problems but do not replace a restore test. SFTP upload verification compares file sizes.

### Upgrading to 19.0.1.6.0

Upgrade the module to create its Job Queue scheduled action, and keep Odoo cron workers running for manual and scheduled backups. The upgrade preserves the existing configuration and filestore choices. Review the configured limits: the local directory maximum (100 GB by default) and SFTP transfer timeout (3600 seconds by default) are now enforced; `0` disables either limit. Keep job history so retention can identify recorded copies. Odoo 19's Python 3.10 minimum and the `asyncssh<2.24` dependency remain supported.

## Installation

### 1. Install Dependencies

The list ships inside the module folder, as `database_ultimate_backup_lite/requirements.txt`, so it is also included in the module download. Install it with the same Python (or virtual environment) that runs Odoo:

```bash
pip install -r /path/to/addons/database_ultimate_backup_lite/requirements.txt
```

**Odoo.sh is not supported** by the Lite edition: Odoo.sh blocks `pg_dump` for tenant databases, so backups fail before any upload. Odoo.sh backups require the Full edition.

The manifest's `external_dependencies` declare the minimum AsyncSSH version, so Odoo refuses to install or upgrade the module while it is missing or too old. Checking that version requires the `packaging` library, which is included in the requirements file.

### 2. Install the Module

1. Copy the `database_ultimate_backup_lite` folder to your Odoo addons directory
2. Update the apps list: Go to Apps > Update Apps List
3. Search for "Database Ultimate Backup Lite"
4. Click Install

### 3. Configure Permissions

Assign users to backup groups:
- **Settings > Users & Companies > Users**
- Select a user and go to the "Database Backup" tab
- Assign appropriate group:
  - **User**: View backup configurations and jobs (read-only access)
  - **Administrator**: Full access to create, modify, and execute backups

## Quick Start Guide

### Step 1: Configure a Storage Provider

#### Option A: Local Storage

Navigate to **Database Ultimate Backup Lite > Storage Providers > Local Storage** and create a provider:

```
Name: Local Backup Server
Backup Directory: /opt/odoo/backups
Check Disk Space: Yes (recommended)
Min Free Space: 5 GB
```

#### Option B: SFTP Remote Storage

Navigate to **Database Ultimate Backup Lite > Storage Providers > SFTP Storage** and create a provider:

```
Name: Remote Backup Server
Hostname: backup.example.com
Port: 22
Username: backup_user
Password: ********
Remote Directory: /home/backups/odoo
Create Remote Directories: Yes
```

Use the **Test Connection** button to verify the provider is configured correctly.

### Step 2: Create a Backup Configuration

Navigate to **Database Ultimate Backup Lite > Backup Configurations > Create**

```
Name: Daily Production Backup
Database: [automatically populated with current database]
Backup Format: ZIP Archive
Include Filestore: Yes

Storage Providers:
- Select your local and/or SFTP storage providers

Retention Policy: Keep Last N Backups
Number of Backups to Keep: 7

Options:
- Verify Backup Integrity: Yes
- Notify on Failure: Yes

Notification Emails: admin@example.com
```

Click **Save**.

### Step 3: Test Your Configuration

1. Click the **Test Providers** button to verify all providers are accessible
2. Click **Create Backup Now** to queue a manual test backup
3. Open **Backup Jobs** and refresh to see the completed result, logs and SHA-256 checksum
4. Verify the backup file exists in your storage location

The **Database Ultimate Backup Lite Job Queue** scheduled action is enabled on installation and processes pending jobs every minute. Odoo cron workers must be running. Uploads remain sequential. Repeated requests for the same configuration are rejected while a job is pending or running; **Retry Backup** creates a new job and preserves the previous attempt.

### Step 4: Enable Automated Backups

The scheduler has a daily interval and is disabled initially. Activate it when your configuration is ready.

To customize the schedule:
1. Go to **Settings > Technical > Automation > Scheduled Actions**
2. Search for "Database Ultimate Backup Lite Scheduler"
3. Edit the **Execute Every** field to your preferred interval
4. Set the **Next Execution Date** if needed
5. Enable the scheduled action

**Active backup configurations** will automatically run according to the cron schedule.

## Configuration Reference

### Backup Formats

| Format | Description | Use Case |
|--------|-------------|----------|
| **ZIP Archive + filestore** | Database and file-backed attachments | Full system backups, recommended for production |
| **ZIP Archive without filestore** | Database packaged as ZIP, without file-backed attachments | Smaller backups when the filestore is backed up separately |
| **PostgreSQL Dump** | PostgreSQL custom-format dump, no filestore | Database-only backups |

Odoo 19's database manager can restore both ZIP backups and PostgreSQL custom dumps. Custom dumps can also be restored with `pg_restore --no-owner --dbname=restored_db backup.dump` into an empty database. Backups without the filestore cannot recover file-backed attachments; restore the matching filestore separately if needed.

**Include Filestore** is enabled by default and applies only to ZIP backups. Each job records its own selection, so changing a configuration does not rewrite the backup history. Updating from an earlier release preserves the existing ZIP-with-filestore behavior.

Only Backup Administrators can run backups, test connections, transfer or delete backup files, and read SFTP passwords. Backup Users retain read-only access to configurations and job history. A backup with failed destinations is shown as a warning and uses the failure-notification setting.

### Retention Policies

| Policy | Description | Example |
|--------|-------------|---------|
| **Keep Last N Backups** | Maintains the most recent N backups | Keep last 7 backups = 1 week of daily backups |
| **Keep for N Days** | Retains recent backups and always preserves the newest known copy | Keep 30 days, plus the latest copy if all are older |
| **Keep All Backups** | Disables automatic deletion for this configuration | Archive without automatic retention |

Retention only deletes successful uploads recorded for the current configuration and destination. Untracked files, unknown dates and ambiguous legacy locations are preserved. Keep the job history: deleting it also removes the evidence used to identify owned copies. Cleanup runs after successful or partially successful backups and through the cleanup scheduled action.

### Backup Name Template

Customize backup filenames using variables:
- `{database}` - Database name
- `{timestamp}` - Timestamp including microseconds
- `{format}` - File extension (`zip` or `dump`)

**Default**: `{database}_{timestamp}.{format}`

A unique suffix is always appended to prevent a repeated filename template from overwriting an earlier run. Partial uploads remain **Warning** and use the failure email preference, even when success emails are disabled.

## Odoo Configuration for Large Databases

Backups, manual ones included, run in Odoo's cron worker, which is bound by `limit_time_real_cron`; when that option is not set, Odoo applies `limit_time_real` (120 seconds by default). On large databases the worker is killed before the dump or upload finishes. Adjust `odoo.conf` and restart Odoo; these values suit a 20-50 GB backup:

```ini
limit_time_real_cron = 10800
limit_memory_soft = 2147483648
limit_memory_hard = 2684354560
```

- **Time:** aim for 2-3 times the duration your backup jobs actually take (see the job's **Duration**).
- **CPU time:** `limit_time_cpu` does not need to be raised for backups. In multi-worker mode Odoo stops a worker that uses more CPU time than this in one task; the module lifts the limit while a backup runs and sets it again when the backup ends. Versions before 19.0.1.7.1 needed a higher value.
- **Interrupted backups:** when Odoo stops a backup (time limit, memory limit or restart), the queue starts it once more and then marks it as failed. The message names the time limit Odoo applied, or points to the server log when the backup stopped well before that limit. The temporary files of the stopped attempt are removed before the next backup starts. When the attempt stopped during the upload, the next one first looks for the file it was uploading at each destination: a complete copy is recorded as the backup instead of making and uploading another one (the job ends as Warning if only some destinations have it), and unfinished uploads of that file (partial local or SFTP copies) are removed. On Odoo 19 in threaded mode (`workers = 0`), `limit_time_real_cron = 0` does not remove the time limit (Odoo then applies `limit_time_real`), so use a positive value.
- **Memory:** keep both memory limits at least at Odoo's defaults (2 GB soft, 2.5 GB hard). They limit virtual memory per worker, not physical RAM; lower values can make backups fail with "Cannot allocate memory".
- **Comments:** `odoo.conf` only accepts comments on their own line (starting with `;` or `#`). A line such as `limit_memory_hard = 2684354560 ; 2.5 GB` keeps the comment as part of the value and Odoo fails to start.

## Unreferenced Filestore Files

Every ZIP backup that includes the filestore writes a line like this to its log:

```
Filestore: 152,310 files (48.20 Gb) added to the backup. 109,412 of them (21.00 Gb) are not used by any attachment. Odoo does not remove them on its own. They are still in this backup; see "Unreferenced Filestore Files" in the README.
```

**Where these files come from.** Odoo stores the content of each attachment in the filestore, in a file named after its SHA-1 checksum (`ab/ab12...`). Odoo marks a file in the filestore's `checklist` folder when it writes the file and when an attachment is deleted through Odoo. The daily scheduled action **Base: Auto-vacuum internal data** then deletes the marked files that no attachment uses and clears the mark of the others. Odoo never looks at unmarked files, so it keeps forever a file whose last attachment goes away without marking it, for example:

- attachments deleted with SQL (`DELETE FROM ir_attachment`), by hand, by a third-party module or by a migration script;
- a filestore copied or restored from another database, or from an older copy of this one;
- a `checklist` folder lost when the filestore was copied or restored without it;
- on Odoo 18 and 19, a worker stopped between writing a file and marking it.

When the line says that files are marked for Odoo's own cleanup but they stay from one backup to the next, that cleanup is not running. Check that **Base: Auto-vacuum internal data** is active and does not fail, and whether attachments are stored in the database (system parameter `ir_attachment.location` set to `db`), where Odoo skips it.

**Why the backup keeps them.** A file that no attachment uses is not needed to restore the database. But the module cannot tell a leftover from the only copy of a document deleted by mistake, so every backup contains the whole filestore, and the line only shows how much space these files take. Only files named like Odoo's attachment files are counted: the `checklist` and `upload` folders, and folders written by other modules, never are. The figures are read just before the filestore is archived, so attachments created while the backup runs can shift them slightly.

**Listing them.** In Odoo's shell (`odoo-bin shell -c <config file> -d <database>`):

```python
import os, re
filestore = env['ir.attachment']._filestore()
env.cr.execute("SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname IS NOT NULL")
used = {name for name, in env.cr.fetchall()}
attachment_file = re.compile(r'([0-9a-f]{2})/\1[0-9a-f]{38}')
unused = []
for folder in sorted(os.listdir(filestore)):
    if not re.fullmatch(r'[0-9a-f]{2}', folder):
        continue
    for name in os.listdir(os.path.join(filestore, folder)):
        fname = f'{folder}/{name}'
        if attachment_file.fullmatch(fname) and fname not in used:
            unused.append((fname, os.path.getsize(os.path.join(filestore, fname))))
print(len(unused), 'files,', round(sum(size for _, size in unused) / 1024 ** 3, 2), 'GB')
```

**Removing them (optional, at your own risk).** The module never deletes them. To recover the space:

1. Make a backup and check that it restores.
2. Stop Odoo: every server and worker that uses this database. A new attachment with the same content as an unused file reuses that file, so files must not be moved while Odoo runs.
3. Move the files out of the filestore to a folder that you keep; do not delete them. In the same shell, after the listing above:

   ```python
   import shutil
   quarantine = '/var/backups/odoo-unused-files'  # outside the filestore
   for fname, _size in unused:
       target = os.path.join(quarantine, fname)
       os.makedirs(os.path.dirname(target), exist_ok=True)
       shutil.move(os.path.join(filestore, fname), target)
   ```

4. Start Odoo and use it for a while. If a document or an image shows as empty, move its file back to the same folder of the filestore.

## Troubleshooting

### Common Issues

**"No storage providers configured"**
- Configure at least one storage provider (Local or SFTP) before creating backups
- Ensure the provider is set to Active

**"Backup failed: disk space"**
- Check available disk space on backup destinations
- Reduce retention count or days
- Run cleanup manually to free space

**"No space left on device while writing temporary files" or "Not enough space for this backup's temporary files"**
- A backup needs room for the plain SQL dump and the archive at the same time (about the database size plus the filestore). The **Check Working Directory** button of the configuration shows the directory used, its free space and the space the backup needs.
- Since Ubuntu 24.10 and Debian 13, `/tmp` is stored in RAM (tmpfs) and limited to half of it; check with `findmnt /tmp`. The module then writes its temporary files to `backup_tmp` in Odoo's data directory, or `/var/tmp`, instead. To choose the directory yourself, set **Working Directory** in the configuration (Database Settings tab), or start Odoo with `TMPDIR` pointing to a directory on disk.

**"AsyncSSH library not found"**
- Install the requirements: `pip install -r /path/to/addons/database_ultimate_backup_lite/requirements.txt`
- Restart the Odoo service after installation

**"Cannot allocate memory" or the backup stops after a few minutes**
- The cron worker reached `limit_memory_hard` or `limit_time_real_cron`; see [Odoo Configuration for Large Databases](#odoo-configuration-for-large-databases)

**"SFTP connection failed"**
- Verify hostname, port, username, and password
- Ensure the SFTP server is reachable from the Odoo server
- Check firewall rules for SSH port (default: 22)
- Use the Test Connection button to diagnose issues

**"Scheduled backups not running"**
- Verify the cron job is active: Settings > Technical > Scheduled Actions
- Check backup configuration is marked as Active
- Review system logs for cron execution errors

## Need Multi-Cloud Storage?

Upgrade to **Database Ultimate Backup** (Full Edition) for enterprise-grade multi-cloud support:

- **AWS S3** - Storage classes, encryption, versioning
- **Google Drive** - My Drive with OAuth, or a Shared Drive with a service account
- **Dropbox** - Uploads in parts, each backup checked against Dropbox's content hash
- **Microsoft OneDrive** - Personal and work or school accounts
- **Azure Blob Storage** - Storage tiers, geo-redundancy
- **Google Cloud Storage** - Flexible classes, KMS encryption
- **DigitalOcean Spaces** - Cost-effective cloud storage
- **Parallel Uploads** - Upload to multiple providers simultaneously
- **Server-side Encryption** - AES256 and KMS encryption

## Support

- **GitHub Issues**: https://github.com/renelhs/database-ultimate-backup-lite/issues

## License

This module is licensed under the MIT License. See [LICENSE](LICENSE) file for details.

## Credits

### Author
- René Hechavarría

### Built With
- Odoo 19.0 Community/Enterprise Framework
- AsyncSSH for high-performance SFTP transfers
- Strategy design pattern for extensibility

---

**Database Ultimate Backup Lite** - Free local & SFTP backup solution for Odoo 19.0
