# Changelog

All notable changes to the Database Ultimate Backup Lite module will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [19.0.1.8.1] - 2026-12-11

### Added

- **Filestore figures in the backup log**: each ZIP backup that includes the filestore now logs how many files it archived and their size, how many of them no attachment uses, and how many of those Odoo will remove on its own. Odoo removes only the files of attachments deleted through Odoo; files left by attachments deleted with SQL or by a migration script, or by a filestore copied from another database, stay forever. The backup still archives them, because the module cannot tell a leftover from the only copy of a document deleted by mistake. The new README section "Unreferenced Filestore Files" explains where they come from, how to list them and how to move them out of the filestore safely.

### Notes

- **Upgrade note:** no database change and no new Python dependency. Backups contain the same files as before.

---

## [19.0.1.8.0] - 2026-12-11

### Fixed

- **A stopped upload no longer leaves a duplicate backup that retention never deletes**: when the Odoo process stopped during an upload (a worker killed, a memory limit, a restart), the file could already be at the destination, but the attempt's name was lost with it. The next attempt made a new backup under a new name and uploaded it again, and the first file was never recorded, so the retention policy never deleted it. Right before uploading, each attempt now saves the file's name, size and checksum. The next attempt first looks for that file at each destination: a copy with the same name and size is recorded as the backup, and no new backup is made. When only some destinations hold the file, the job ends as **Warning** and the backup is not made again, since its temporary file is gone. When no destination holds it, the backup runs again as before.
- **SFTP uploads no longer leave a truncated backup under a valid name**: an upload stopped in the middle left a partial file under the backup's own name, which looked like a finished backup. Files are now uploaded as `.<name>.part` and renamed when complete. Before the next attempt, the module removes the partial copies of the stopped attempt's file, and deletes a copy whose size does not match. Only that file is touched, never another backup or an upload in progress.

### Changed

- **Local destinations stage copies under the backup's name** (`.<name>.<random>.part`), and the retention cleanup removes staging copies left untouched for a day, including the `.upload-*` copies of earlier versions.
- **Less CPU time and disk reads per backup**: files are copied into the archive in 1 MiB blocks instead of 8 KiB, and local destinations check their copy by comparing it with the archive once, instead of computing the SHA-256 of both files in 4 KiB blocks.

### Upgrade notes

- Upgrade the module: it adds a small table that holds what an attempt is uploading until the attempt ends. No new Python dependency.
- Duplicates left before this version cannot be told apart from your own files, because their names were never recorded: the module never deletes them. Delete them by hand.

---

## [19.0.1.7.1] - 2026-12-09

### Fixed

- **Large backups are no longer stopped by `limit_time_cpu`**: in multi-worker mode (`workers` above 0), Odoo stops a worker that uses more than `limit_time_cpu` seconds of CPU time in one task (60 by default). A backup compresses, checks and uploads the whole archive in one task, so a large backup passed the limit and its worker was stopped, sometimes in the last seconds of the upload: the file reached the destination, but the backup was started again and marked as failed after its second attempt. The module now lifts this limit while a backup runs and sets it again when the backup ends. `limit_time_real_cron` still limits how long a backup may take. When a backup uses more CPU time than the limit, its log says so.
- **A finished backup stays recorded when Odoo stops right after the upload**: the outcome of a backup was saved only after the notification and the retention cleanup. When the process stopped during those, the uploaded file was left without a record: the backup ran again, and the retention policy never deleted the first file. The outcome is now saved as soon as the backup ends.
- **The failure message no longer blames a time limit that was not reached**: after two stopped attempts, the message always advised raising `limit_time_real_cron`, even when the backup had stopped after a few minutes under a limit of several hours. When the last attempt stopped well short of the limit, the message now says the limit is not the cause and points to the server log.

### Upgrade notes

- No database change and no new Python dependency. `limit_time_cpu` no longer needs to be raised for backups; a value already raised can stay.
- A backup stopped at the end of its upload before this version may have left its file at the destination while the job shows an error. The retention policy only deletes the files of recorded successful backups, so delete such files by hand.

---

## [19.0.1.7.0] - 2026-12-08

### Added

- **Working directory for temporary files**: a new **Working Directory** field (Database Settings tab of the configuration) sets where backups write their temporary files: the database dump and the archive. Leave it empty to let the module choose, which suits most servers.
- **Check Working Directory** button: shows which directory the next backup would use, its filesystem, its free space and how much space the backup needs. It creates and uploads nothing. The Database Settings tab also shows a notice when the system temporary directory is stored in memory.

### Fixed

- **Backups no longer fill a `/tmp` stored in memory**: since Ubuntu 24.10 and Debian 13, `/tmp` is a tmpfs by default (Ubuntu 26.04 is the first LTS with it). It lives in RAM and is limited to half of it, so large backups failed with "No space left on device" after a server upgrade, and smaller ones used the server's memory. When no working directory is set, the module now uses the system temporary directory only if it is on disk and has room for the backup; otherwise it uses `backup_tmp` in Odoo's data directory, or `/var/tmp`. A tmpfs is used only when no directory on disk has room. `TMPDIR` set to a directory on disk is still used as given. Nothing changes on servers where `/tmp` is on disk and large enough.

### Changed

- **Space is checked before the backup starts**: the module estimates the space the backup needs (the size of the database tables, indexes excluded, plus the filestore) and logs it with the directory used. When no directory has room even for the filestore, the backup fails within seconds, naming each directory and its free space, instead of failing in the middle of the dump.
- **Clearer disk errors**: "No space left on device" and "Permission denied" errors name the directory in use and, for a tmpfs, explain that it is stored in RAM and how to point backups to a disk. The job form shows the working directory of each backup.
- **The stale sweep covers every working directory**: the system temporary directory, `backup_tmp` in Odoo's data directory, `/var/tmp`, the configured working directories and those recorded on earlier jobs.

### Upgrade notes

- No new Python dependency. Upgrade the module to add the Working Directory field and the job's recorded directory.
- Odoo's data directory (`data_dir`) holds the filestore, so it is usually on a disk large enough for backups. Its `backup_tmp` subfolder is created on the first backup that needs it and only holds files while a backup runs.

---

## [19.0.1.6.5] - 2026-11-10

### Security

- **Neutralized copies drop the SFTP password**: Odoo reads
  `data/neutralize.sql` when it neutralizes a database
  (`odoo-bin neutralize`, or a restore or duplication with "Neutralize" in
  the database manager). The SFTP password is now cleared there, so a copy
  of production can no longer upload to, list or delete from the production
  SFTP server. Odoo runs that file before any module upgrade, so only the
  columns that exist in the copy are cleared and databases from earlier
  versions are neutralized too.

### Upgrade notes

- No database change and no new Python dependency.
- After neutralizing a database, its SFTP destinations remain without their
  password. To back up that copy, enter the password again, preferably for a
  separate server.
- Destinations that authenticate with the SSH keys of the Odoo server's
  system user are not affected: those keys are not stored in the database,
  so a copy running on the same server can still connect with them.

---

## [19.0.1.6.4] - 2026-11-09

### Fixed

- **Temporary files of interrupted backups are freed before the next
  backup**: when a scheduled action passes its time limit in threaded mode
  (`workers = 0`), Odoo reloads itself with `execv` and keeps its PID (PID
  1 in a container). The stale sweep only compared PIDs, so it took the
  leftover of the stopped backup, often several GB in `/tmp`, for a running
  backup and kept it for up to 24 hours; each retry added another copy
  until the disk was full ("No space left on device"). Temporary folders
  now also record a token drawn when Odoo starts (and again in each prefork
  worker), the host and PID namespace, and the process start time. The
  sweep removes the folder of a stopped, reloaded or reused-PID process at
  once, and never removes the folder of a running backup, however long it
  runs. Folders from another host or container sharing the temporary
  directory are only removed after 24 hours.
- **Backups whose Odoo process stops are no longer started every minute
  forever**: a stop (time limit, memory limit, restart) left no error
  behind, so the job went back to the queue and ran again a minute later,
  reloading Odoo each time without any notification. Each attempt is now
  saved before the backup starts. A stopped backup is started once more;
  after two stopped attempts it is marked as failed and the failure
  notification is sent, naming the time limit Odoo applies
  (`limit_time_real_cron`, or `limit_time_real` when it does not apply) and
  how to raise it. Backups that fail with an error, such as a full disk,
  are still not retried.

### Changed

- **Running backups show as Running**: the status is saved when a backup
  starts. The job form shows a notice while it runs and the number of
  attempts after a retry.

### Upgrade notes

- No new Python dependency. Upgrade the module to add the attempt counter
  to backup jobs.
- Folders left by earlier versions only record a PID: they are removed
  after 2 hours, or 24 hours while that PID belongs to another running
  process. To reclaim the space at once, delete `/tmp/odoo_backup_*` while
  no backup is running.
- A backup that takes longer than Odoo's limit for scheduled actions is
  stopped twice and then reported. Set `limit_time_real_cron` in
  `odoo.conf` well above the time your backups take (see "Odoo
  Configuration for Large Databases" in the README).
- `limit_time_real_cron = 0` on Odoo 19 in threaded mode (`workers = 0`)
  does not remove the limit: Odoo 19 then applies `limit_time_real` (120
  seconds by default). Use a positive value instead.

---

## [19.0.1.6.3] - 2026-11-05

### Changed

- The information box in the Storage Providers section, the store summary,
  the edition comparison on the app page and the README now name Dropbox
  and Microsoft OneDrive among the destinations of Database Ultimate Backup,
  which added them in 19.0.2.6.0.

---

## [19.0.1.6.2] - 2026-11-04

### Changed

- The Storage Providers section of a backup configuration shows an
  information box pointing to Database Ultimate Backup on Odoo Apps for
  Amazon S3, Google Drive, Azure, Odoo.sh or encryption. The note under the
  providers now only states what the Lite supports.
- The app is listed as "Database Ultimate Backup Lite: Free Auto Backup to
  Local & SFTP", and the summary names the destinations and email alerts.

---

## [19.0.1.6.1] - 2026-10-22

### Added

- Ship `requirements.txt` inside the module folder, so the store download
  includes the Python dependencies. The repository-root file now includes it
  with `-r`. It adds `packaging`, which Odoo 19 needs to check versioned
  `external_dependencies`.
- Document installing the requirements and the recommended `odoo.conf` memory
  and time limits for large databases, on the app page and in the README.

### Changed

- Declare the minimum AsyncSSH version in `external_dependencies`
  (`asyncssh>=2.21.0`): Odoo now refuses to install or upgrade the module
  (including `-u all`) while it is missing or older. The `<2.24` upper bound
  stays in `requirements.txt` only.
- Correct the store page footer version.

### Upgrade notes

- Install the updated `requirements.txt` (including `packaging`) before
  upgrading the module; otherwise Odoo blocks the upgrade with a message naming
  the missing library.

---

## [19.0.1.6.0] - 2026-10-05

### Added

- Queue manual and scheduled backups with duplicate-request protection, isolated
  job failures, and a dedicated worker. Retrying creates a new job and preserves
  the original attempt and its logs.
- Record SHA-256 checksums, fully parse PostgreSQL archives with `pg_restore`,
  and reject empty SQL files inside ZIP backups.
- Add regression coverage for the queue, retention, permissions, SFTP host keys,
  transfer timeouts, and temporary-file cleanup alongside the Odoo 19 tests.

### Security

- Restrict transfer and scheduler methods to internal use, require Backup
  Administrator access, and validate local and SFTP filenames.
- Publish verified local uploads atomically with private permissions. Treat
  verification errors as failures and enforce the configured directory limit.
- Limit retention to successful uploads recorded for each configuration and
  destination. Preserve the latest copy, untracked files, and ambiguous history.

### Fixed

- Use Odoo 19's email builder and parameter APIs while preserving partial-success
  alerts. Keep checksum calculation and timeout handling compatible with Python 3.10.
- Enforce SFTP transfer timeouts, ignore inactive destinations, generate unique
  filenames, and distinguish providers that share a display name.

### Changed

- Manual backups now require the enabled Job Queue cron and running Odoo cron
  workers. Refresh the job form to see the completed result.
- Existing storage and transfer limits now take effect. Retention relies on the
  recorded job history; deleting history leaves those copies outside cleanup.
- Preserve the Odoo 19 ACLs, dump implementation, and 19.0.1.5.0 migration.

---

## [19.0.1.5.0] - 2026-10-04

### Added

- Optional filestore inclusion for ZIP backups, enabled by default and recorded
  on each backup job. Existing ZIP jobs retain their original filestore policy;
  PostgreSQL custom dumps are marked as excluding the filestore.

### Fixed

- Reject failed `pg_dump` processes and report their error output, including
  custom dumps that produced partial content. Reject empty backups even when
  optional integrity verification is disabled.
- Detect corrupt ZIP members returned by `testzip()` before uploading backups.
- Preserve partial-upload warnings in configuration statistics, UI notifications,
  and email alerts instead of reporting complete success.
- Correct the failed-backup search filter and use the Odoo 19 display-name API
  for provider labels.
- Allow Backup Administrators to run backups without also granting access to
  technical Scheduled Actions settings.

### Security

- Check write access before storage operations, connection tests, and retention
  actions. Restrict SFTP password access and action buttons to Backup Administrators.
- Exclude filestore symlinks that resolve outside the filestore root.

### Changed

- Refresh the app icon, banner, store layout, and screenshots for Odoo 19 while
  preserving prior release notes.
- Remove the Full-edition dashboard and cloud-provider preview menus, actions,
  and transient model. Keep unobtrusive notes in storage and notification
  settings, plus the edition comparison and Full-edition link on the store page.
- Limit AsyncSSH to versions below 2.24 for compatibility.

---

## [19.0.1.4.2] - 2026-06-26

### Changed

- **Odoo.sh is now explicitly unsupported**: the module documentation and store
  description now state that Lite backups run on On Premise only — Odoo Online
  (SaaS does not allow third-party modules) and Odoo.sh are not available. A new
  *Platform Availability* section in the store description makes this clear up
  front.

### Fixed

- **Fail fast on Odoo.sh instead of producing an empty backup**: Odoo.sh revokes
  the tenant role's read access to `pg_settings` (CVE-2024-7348 hardening), so
  `pg_dump` aborts and previously left a silently empty/corrupt dump. Backups now
  detect Odoo.sh (via the platform's `backup.daily` directory) and stop with a
  clear, actionable error pointing to Database Ultimate Backup (Full), which
  ships native Odoo.sh backup support. Self-hosted/On-Premise behaviour is
  unchanged.

---

## [19.0.1.4.1] - 2026-06-12

### Security

- **Dump authorization hardened by group membership**: the in-method check in
  `backup_job._create_database_dump` previously relied on `is_manual`, a
  caller-controlled context flag defaulting to `True`, so it never actually
  gated anything. Database dumps now require the backup cron user or explicit
  **Backup Administrator** (`group_backup_admin`) membership, verified via
  `has_group` on every dump; `is_manual` is kept only as audit metadata. Because
  `_dump_db` intentionally bypasses Odoo's `@check_db_management_enabled` gate
  (so backups keep working when `list_db = False`), access is governed by this
  group rather than the server setting — restrict group membership accordingly.

---

## [19.0.1.4.0] - 2026-06-12

### Added

- **In-app discovery of cloud storage destinations**: the *Storage Providers*
  menu now lists Amazon S3, DigitalOcean Spaces, Azure Blob Storage, Google
  Cloud Storage and Google Drive (each marked *(Full)*). Opening one shows what
  the destination offers in the Full edition — multi-cloud redundancy, parallel
  uploads, server-side encryption and team alerts — with a link to learn more.
- **Dashboard preview**: a new *Dashboard (Full)* entry describes the Full
  edition's real-time monitoring dashboard (KPI tiles, 30-day success rate,
  storage totals and trend charts).
- **Notification options note**: the backup configuration's *Notifications* tab
  now mentions that Slack, Microsoft Teams, Telegram and webhook alerts are
  available in the Full edition, alongside the existing email notifications.

### Notes

- These additions are purely informational. Every existing Lite feature — local
  storage, SFTP, scheduling, retention and email notifications — keeps working
  exactly as before, with no popups, reminders or workflow interruptions.

---

## [19.0.1.3.0] - 2026-06-12

### Security

- **SFTP host key verification (trust on first use)**: SFTP connections
  previously ran with `known_hosts=None`, i.e. no server identity check at
  all, leaving backups exposed to man-in-the-middle interception. The provider
  now pins the server's public host key automatically on the first successful
  connection and validates every subsequent connection against it — no extra
  configuration or `known_hosts` file required, so first-time setup is
  unchanged.

### Added

- **`Verify Server Host Key` toggle** (default: enabled) on the SFTP provider,
  plus a read-only **Host Key Fingerprint** (SHA-256) shown under
  *Connection Settings → Host Key Security*. The fingerprint can be checked
  against `ssh-keyscan <hostname>` run on a trusted machine.
- **`Reset Pinned Host Key` button** (with confirmation) for the legitimate
  case where the SFTP server was reinstalled or migrated and its host key
  changed.
- **Actionable host-key mismatch errors**: connection, upload, download and
  delete operations now report an explicit security warning — including the
  pinned fingerprint and the reset procedure — instead of the raw asyncssh
  "Host key is not trusted" error.
- **Test Connection** result now reports the host key status
  (pinned / verified / verification disabled).

### Fixed

- **Stale-temp sweep could delete the working directory of a long-running
  backup**: the hourly sweep (and the sweep at the start of every run)
  removed any `/tmp/odoo_backup_*` dir older than 2 hours — including the
  temp dir of a backup *still in progress* on a large database, corrupting
  the archive mid-write with no error trail. Every temp dir now records its
  owner process PID in a `.odoo_backup_owner` marker; the sweep only removes
  dirs whose owner process is gone (SIGKILL, OOM, restart), so a backup can
  legitimately run for many hours without being swept out from under the
  worker. A 24-hour hard cap still bounds leakage in the pathological case
  where a recycled PID matches an unrelated live process. Dirs created by
  older versions of the module (no marker) keep the previous age-based
  cleanup.

### Notes

- Existing SFTP providers pin their server's key on the next successful
  connection or backup run; no manual action is needed after upgrading.

---

## [19.0.1.2.0] - 2026-06-01

### Reliability & Large-Database Performance

Hardening pass focused on backups of large databases and on never leaving
temporary files stranded under `/tmp`.

### Changed

#### Backup engine
- **No more filestore double-copy**: the filestore is now streamed straight
  into the backup archive from its live location instead of being copied into
  a temp directory first. This removes the peak doubled disk footprint that
  could exhaust `/tmp` on large databases.
- **Lower CPU usage on large filestores**: filestore entries are stored
  uncompressed (they are already-compressed binaries — images, PDFs, etc.),
  while `dump.sql` and `manifest.json` stay compressed. This prevents the cron
  worker from exhausting `limit_time_cpu` and being killed mid-archive on big
  databases. Archives remain fully restore-compatible.
- **ZIP64 enabled**: filestores larger than 4 GiB now archive correctly.
- **Robust temp-dir cleanup**: each run owns its temporary directory end-to-end
  and always cleans it up, logging (instead of silently swallowing) any cleanup
  failure.

### Added
- **Hourly stale temp sweep**: a new scheduled job removes leftover
  `odoo_backup_*` temp directories stranded by a killed worker, an Odoo restart
  mid-backup, or a cleanup failure under disk pressure.
- **Friendlier error messages**: common failures (disk full, permission denied)
  are reported as clear, actionable messages instead of raw tracebacks.
- **Human-readable duration**: backup jobs now show duration as e.g. "1h 2m 15s".
- **Sub-MB backup size precision**: backup size is stored with decimal precision.

### Fixed
- Corrected status colour decorations on the Recent Backup Jobs list in the
  configuration form (were keyed off obsolete status values and never applied).

---

## [19.0.1.1.0] - 2026-02-10

### SFTP Remote Storage Support

Added SFTP/SSH remote storage provider, making the Lite edition a truly functional
off-site backup solution.

### Added

#### SFTP Storage Provider
- **Remote Backup Storage**: Securely transfer backups to any SSH/SFTP server
- **High-Performance Transfers**: Powered by AsyncSSH for fast, reliable uploads
- **Password Authentication**: Simple password-based SFTP authentication
- **Automatic Directory Creation**: Optionally create remote directories on the fly
- **Upload Verification**: Automatic file size verification after transfer
- **Configurable Timeouts**: Connection and transfer timeout settings
- **File Permission Preservation**: Optionally preserve file permissions during transfer
- **Remote Backup Management**: List, download, and delete backups on remote servers
- **Disk Space Monitoring**: Remote server disk space information

#### Configuration Updates
- SFTP providers can now be assigned to backup configurations alongside local providers
- New SFTP Storage menu under Storage Providers
- Updated backup configuration form with SFTP provider selection

### Changed
- Module now requires `asyncssh` Python package (`pip install asyncssh`)
- Updated module description to reflect SFTP capabilities

---

## [19.0.1.0.0] - 2026-02-06

### Initial Release (Lite Edition)

Free local backup solution for Odoo 19.0 - zero external dependencies.

### Added

#### Core Features
- **Backup Configuration Model**: Create and manage multiple backup configurations
- **Backup Job Model**: Track individual backup executions with detailed monitoring
- **Multiple Backup Formats**: Support for ZIP archives (with filestore) and PostgreSQL dumps
- **Automated Scheduling**: Cron-based scheduled backups with configurable intervals
- **Manual Backup Execution**: On-demand backup creation via UI button

#### Local Storage Provider
- Store backups on local filesystem or network-mounted drives
- Directory organization with date-based folders
- Disk space checking and monitoring
- Integrity verification
- Storage information display

#### Advanced Features
- **Backup Verification**: Automatic integrity checking of backup files
- **Flexible Retention Policies**: Keep last N backups or retain for N days
- **Automated Cleanup**: Automatic removal of old backups based on retention policy
- **Email Notifications**: Configurable notifications for backup success/failure
- **Custom Filename Templates**: Customize backup filenames with variables

#### Monitoring & Statistics
- **Backup Job History**: Complete history of all backup operations
- **Success Rate Tracking**: Monitor backup reliability over time
- **Detailed Job Information**: Duration, file size, status, error messages
- **Provider-specific Results**: Track upload results for each storage provider

#### Security & Access Control
- **Two-tier User Groups**: User (read-only) and Administrator (full access)
- **Model-level Access Rules**: Granular permissions per model and operation
- **System User**: Dedicated user for automated cron operations

---

## Need Multi-Cloud Storage?

Upgrade to **Database Ultimate Backup** (Full) for enterprise multi-cloud support:
- AWS S3, Azure Blob Storage, Google Cloud Storage
- DigitalOcean Spaces
- Parallel uploads to multiple providers simultaneously
- Server-side encryption (AES256, KMS)
- Multi-cloud redundancy

---

## Support

For bug reports, feature requests, or questions:
- **GitHub Issues**: https://github.com/renelhs/database-ultimate-backup-lite/issues

## License

This module is licensed under MIT. See LICENSE file for details.

---
