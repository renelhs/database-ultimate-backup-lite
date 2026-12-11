# Changelog

## [20.0.1.3.1] - 2026-12-11

### Added

- **Filestore figures in the backup log**: each ZIP backup that includes the filestore now logs how many files it archived and their size, how many of them no attachment uses, and how many of those Odoo will remove on its own. Odoo removes only the files of attachments deleted through Odoo; files left by attachments deleted with SQL or by a migration script, or by a filestore copied from another database, stay forever. The backup still archives them, because the module cannot tell a leftover from the only copy of a document deleted by mistake. The new README section "Unreferenced Filestore Files" explains where they come from, how to list them and how to move them out of the filestore safely.

### Notes

- **Upgrade note:** no database change and no new Python dependency. Backups contain the same files as before.

## [20.0.1.3.0] - 2026-12-11

### Fixed

- **A stopped upload no longer leaves a duplicate backup that retention never deletes**: when the Odoo process stopped during an upload (a worker killed, a memory limit, a restart), the file could already be at the destination, but the attempt's name was lost with it. The next attempt made a new backup under a new name and uploaded it again, and the first file was never recorded, so the retention policy never deleted it. Right before uploading, each attempt now saves the file's name, size and checksum. The next attempt first looks for that file at each destination: a copy with the same name and size is recorded as the backup, and no new backup is made. When only some destinations hold the file, the job ends as **Warning** and the backup is not made again, since its temporary file is gone. When no destination holds it, the backup runs again as before.
- **SFTP uploads no longer leave a truncated backup under a valid name**: an upload stopped in the middle left a partial file under the backup's own name, which looked like a finished backup. Files are now uploaded as `.<name>.part` and renamed when complete. Before the next attempt, the module removes the partial copies of the stopped attempt's file, and deletes a copy whose size does not match. Only that file is touched, never another backup or an upload in progress.

### Changed

- **Local destinations stage copies under the backup's name** (`.<name>.<random>.part`), and the retention cleanup removes staging copies left untouched for a day, including the `.upload-*` copies of earlier versions.
- **Less CPU time and disk reads per backup**: files are copied into the archive in 1 MiB blocks instead of 8 KiB, and local destinations check their copy by comparing it with the archive once, instead of computing the SHA-256 of both files in 4 KiB blocks.

### Upgrade notes

- Upgrade the module: it adds a small table that holds what an attempt is uploading until the attempt ends. No new Python dependency.
- Duplicates left before this version cannot be told apart from your own files, because their names were never recorded: the module never deletes them. Delete them by hand.

## [20.0.1.2.1] - 2026-12-09

### Fixed

- **Large backups are no longer stopped by `limit_time_cpu`**: in multi-worker mode (`workers` above 0), Odoo stops a worker that uses more than `limit_time_cpu` seconds of CPU time in one task (60 by default). A backup compresses, checks and uploads the whole archive in one task, so a large backup passed the limit and its worker was stopped, sometimes in the last seconds of the upload: the file reached the destination, but the backup was started again and marked as failed after its second attempt. The module now lifts this limit while a backup runs and sets it again when the backup ends. `limit_time_real_cron` still limits how long a backup may take. When a backup uses more CPU time than the limit, its log says so.
- **A finished backup stays recorded when Odoo stops right after the upload**: the outcome of a backup was saved only after the notification and the retention cleanup. When the process stopped during those, the uploaded file was left without a record: the backup ran again, and the retention policy never deleted the first file. The outcome is now saved as soon as the backup ends.
- **The failure message no longer blames a time limit that was not reached**: after two stopped attempts, the message always advised raising `limit_time_real_cron`, even when the backup had stopped after a few minutes under a limit of several hours. When the last attempt stopped well short of the limit, the message now says the limit is not the cause and points to the server log.

### Upgrade notes

- No database change and no new Python dependency. `limit_time_cpu` no longer needs to be raised for backups; a value already raised can stay.
- A backup stopped at the end of its upload before this version may have left its file at the destination while the job shows an error. The retention policy only deletes the files of recorded successful backups, so delete such files by hand.

## [20.0.1.2.0] - 2026-12-08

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

## [20.0.1.1.5] - 2026-11-10

### Security

- **Neutralized copies drop the SFTP password**: Odoo reads `data/neutralize.sql` when it neutralizes a database (`odoo-bin neutralize`, or a restore or duplication with "Neutralize" in the database manager). The SFTP password is now cleared there, so a copy of production can no longer upload to, list or delete from the production SFTP server. Odoo runs that file before any module upgrade, so only the columns that exist in the copy are cleared and databases from earlier versions are neutralized too.

### Upgrade notes

- No database change and no new Python dependency.
- After neutralizing a database, its SFTP destinations remain without their password. To back up that copy, enter the password again, preferably for a separate server.
- Destinations that authenticate with the SSH keys of the Odoo server's system user are not affected: those keys are not stored in the database, so a copy running on the same server can still connect with them.

## [20.0.1.1.4] - 2026-11-09

### Fixed

- **Temporary files of interrupted backups are freed before the next backup**: when a scheduled action passes its time limit in threaded mode (`workers = 0`), Odoo reloads itself with `execv` and keeps its PID (PID 1 in a container). The stale sweep only compared PIDs, so it took the leftover of the stopped backup, often several GB in `/tmp`, for a running backup and kept it for up to 24 hours; each retry added another copy until the disk was full ("No space left on device"). Temporary folders now also record a token drawn when Odoo starts (and again in each prefork worker), the host and PID namespace, and the process start time. The sweep removes the folder of a stopped, reloaded or reused-PID process at once, and never removes the folder of a running backup, however long it runs. Folders from another host or container sharing the temporary directory are only removed after 24 hours.
- **Backups whose Odoo process stops are no longer started every minute forever**: a stop (time limit, memory limit, restart) left no error behind, so the job went back to the queue and ran again a minute later, reloading Odoo each time without any notification. Each attempt is now saved before the backup starts. A stopped backup is started once more; after two stopped attempts it is marked as failed and the failure notification is sent, naming the time limit Odoo applies (`limit_time_real_cron`, or `limit_time_real` while `limit_time_real_cron` is `-1`) and how to raise it. Backups that fail with an error, such as a full disk, are still not retried.

### Changed

- **Running backups show as Running**: the status is saved when a backup starts. The job form shows a notice while it runs and the number of attempts after a retry.

### Upgrade notes

- No new Python dependency. Upgrade the module to add the attempt counter to backup jobs.
- Folders left by earlier versions only record a PID: they are removed after 2 hours, or 24 hours while that PID belongs to another running process. To reclaim the space at once, delete `/tmp/odoo_backup_*` while no backup is running.
- A backup that takes longer than Odoo's limit for scheduled actions is stopped twice and then reported. Set `limit_time_real_cron` in `odoo.conf` well above the time your backups take (see "Odoo Configuration for Large Databases" in the README).

## [20.0.1.1.3] - 2026-11-05

### Changed

- **Dropbox and Microsoft OneDrive named in the Full edition links**: the information box in the Storage Providers section, the store summary, the edition comparison on the app page and the README now list Dropbox and OneDrive among the destinations of Database Ultimate Backup, which added them in 20.0.1.3.0.

## [20.0.1.1.2] - 2026-11-04

### Changed

- **Link to the Full edition in the configuration**: the Storage Providers section of a backup configuration shows an information box pointing to Database Ultimate Backup on Odoo Apps for Amazon S3, Google Drive, Azure, Odoo.sh or encryption. The note under the providers now only states what the Lite supports.
- **Store title**: the app is listed as "Database Ultimate Backup Lite: Free Auto Backup to Local & SFTP", and the summary names the destinations and email alerts.

## [20.0.1.1.1] - 2026-10-22

### Added

- **`requirements.txt` ships inside the module folder**, so the store download includes the Python dependencies. The repository-root file now includes it with `-r`. It adds `packaging`, which Odoo 20 needs to check versioned `external_dependencies`.
- **Installation and server-limit guidance on the app page and in the README**: installing the requirements, and the recommended `odoo.conf` memory and time limits for large databases.
- Regression coverage aligned with 19.0 for the filestore option, corrupt ZIP members, `pg_dump` failures, reader permissions, partial-upload warnings and the scheduler's filestore selection.

### Fixed

- PostgreSQL dump jobs are always created without the filestore flag, including jobs created outside a backup configuration, as on 19.0.
- The failure-notification help now mentions partial storage failures, and the AsyncSSH install hint includes the `<2.24` cap.

### Changed

- **Minimum AsyncSSH version in `external_dependencies`** (`asyncssh>=2.21.0`): Odoo now refuses to install or upgrade the module (including `-u all`) while it is missing or older. The `<2.24` upper bound stays in `requirements.txt` only.
- Store page: restored the release category chips, corrected the footer version and removed provider images that the page did not use.

### Upgrade notes

- Install the updated `requirements.txt` (including `packaging`) before upgrading the module; otherwise Odoo blocks the upgrade with a message naming the missing library.

## [20.0.1.1.0] - 2026-10-04

- Queue manual and scheduled backups with protection against duplicate requests and isolated SQL failures.
- Restrict transfer helpers to internal use, enforce backup administrator permissions and validate local/SFTP filenames.
- Publish verified local uploads atomically with private permissions and enforce configured storage limits.
- Limit retention to recorded copies owned by each configuration; preserve the latest copy, unknown files and ambiguous legacy history.
- Fully validate PostgreSQL archives, reject empty SQL dumps, fail closed on local verification errors and record SHA-256 checksums.
- Apply SFTP transfer timeouts while preserving password protection and SSH host-key pinning.
- Preserve partial-success warnings and retry history, use unique filenames and avoid collisions between providers with the same name.
- Update email notifications to Odoo 20 APIs and clarify scheduling, integrity checks and retention in the documentation.
- Add regression tests for permissions, integrity, retention, queue failures, SFTP and temporary-file cleanup.

## [20.0.1.0.0] - 2026-09-24

### Initial release

- Initial release of Database Ultimate Backup Lite for Odoo 20.0.
- Automated ZIP backups with or without filestore, and PostgreSQL dump backups.
- Local and SFTP storage, integrity verification, retention policies, scheduled backups, and email notifications.
- Backup history and User/Administrator access roles.
