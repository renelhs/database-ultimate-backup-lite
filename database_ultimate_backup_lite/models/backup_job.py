# -*- coding: utf-8 -*-

import os
import hashlib
import uuid
import datetime
import glob
import re
import subprocess
import tempfile
import time
import json
import shutil
import zipfile
import logging

import psutil
import psycopg2.errors

import odoo.release
from odoo.service.db import exp_db_exist
import odoo.sql_db
from odoo import SUPERUSER_ID, models, fields, api, tools
from odoo.modules.registry import Registry
from odoo.exceptions import UserError
from .backup_utils import (
    cron_time_limit, directory_size, filesystem_type, FilestoreUsage, MEMORY_FILESYSTEMS,
    process_origin, process_token, require_backup_admin, suspended_cpu_limit, validate_filename,
)
from odoo.tools.misc import exec_pg_environ, find_pg_tool

_logger = logging.getLogger(__name__)


class BackupJobUpload(models.Model):
    """What a backup attempt is about to upload, saved before the upload starts.

    The queue holds the job's row lock until the attempt ends, and a process
    that stops loses everything that attempt wrote to the job. This record is
    written and committed through a second cursor right before the upload, so
    the next attempt knows the file name, size and checksums the stopped one
    was sending, finds that file at each destination and records it instead of
    making and uploading another backup.

    ``job_id`` is a plain integer on purpose: a foreign key would make the
    insert wait for the job's row lock, held by the very attempt writing it.
    """
    _name = 'backup.job.upload'
    _description = 'Backup Upload Started'
    _order = 'id desc'

    job_id = fields.Integer(required=True, index=True, readonly=True)
    attempt = fields.Integer(readonly=True)
    filename = fields.Char(required=True, readonly=True)
    info = fields.Text(readonly=True, help='JSON: size in bytes and the job values to restore.')

    @api.autovacuum
    def _gc_finished_uploads(self):
        """Drop records of jobs that are no longer running (deleted ones included)."""
        self.env.cr.execute("""
            DELETE FROM backup_job_upload u
            WHERE u.create_date < now() AT TIME ZONE 'UTC' - interval '1 day'
              AND NOT EXISTS (SELECT 1 FROM backup_job j WHERE j.id = u.job_id AND j.status = 'running')
        """)


def _size(num_bytes):
    """Human-readable size that also reads well for zero (human_size gives False)."""
    return tools.human_size(num_bytes) or '0 bytes'


def _describe_filesystem(probe, suffix=''):
    """'tmpfs, in memory' + suffix, 'ext4' + suffix, or '' when the type is unknown (not Linux)."""
    if not probe['fstype']:
        return ''
    return probe['fstype'] + (', in memory' if probe['memory'] else '') + suffix


class BackupJob(models.Model):
    """
    Backup job model representing individual backup executions.
    
    This model tracks the execution of backup operations, including
    progress, results, and detailed logging.
    """
    _name = 'backup.job'
    _description = 'Backup Job'
    _order = 'start_time desc, id desc'
    _rec_name = 'display_name'
    
    # Basic information
    config_id = fields.Many2one(
        'backup.config',
        string='Backup Configuration',
        required=True,
        ondelete='cascade'
    )
    database_name = fields.Char(
        string='Database Name',
        required=True,
        help='Name of the database being backed up'
    )
    backup_format = fields.Selection([
        ('zip', 'ZIP Archive'),
        ('dump', 'PostgreSQL Dump'),
    ], string='Backup Format', required=True)
    include_filestore = fields.Boolean(
        string='Includes Filestore',
        default=True,
        readonly=True,
        help='Whether this ZIP backup includes attachments from the filestore.'
    )
    attempt_count = fields.Integer(
        string='Attempts',
        default=0,
        readonly=True,
        help='How many times the backup queue started this job. A backup whose Odoo process '
             'stops in the middle (time limit, memory limit, restart) is started once more, '
             'then marked as failed.',
    )
    is_manual = fields.Boolean(
        string='Manual Backup',
        default=False,
        help='True if this backup was triggered manually by a user'
    )
    
    # Status and timing
    status = fields.Selection([
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('success', 'Success'),
        ('warning', 'Warning'),
        ('error', 'Error'),
    ], string='Status', required=True, default='pending')
    start_time = fields.Datetime(
        string='Start Time',
        required=True,
        default=fields.Datetime.now
    )
    end_time = fields.Datetime(
        string='End Time'
    )
    duration = fields.Float(
        string='Duration (seconds)',
        compute='_compute_duration',
        store=True,
        help='Total backup duration in seconds'
    )
    duration_human = fields.Char(
        string='Duration',
        compute='_compute_duration_human',
        help='Total backup duration in a human-readable format (e.g. "1h 2m 15s")'
    )

    # File information
    backup_filename = fields.Char(
        string='Backup Filename',
        help='Name of the generated backup file'
    )
    backup_size_mb = fields.Float(
        string='Backup Size (MB)',
        digits=(20, 6),
        help='Size of the backup file in megabytes (with sub-MB precision)'
    )
    backup_size_human = fields.Char(
        string='Backup Size',
        compute='_compute_backup_size_human',
        help='Human-readable backup file size'
    )
    
    # Results and logging
    backup_details = fields.Text(
        string='Backup Details',
        help='Detailed information about the backup process'
    )
    error_message = fields.Text(
        string='Error Message',
        help='Error message if backup failed'
    )
    log_entries = fields.Text(
        string='Log Entries',
        help='Detailed log of backup process'
    )
    
    # Provider results
    provider_results = fields.Text(
        string='Provider Results',
        help='JSON-encoded results from storage providers'
    )
    
    backup_sha256 = fields.Char(string='Archive SHA-256', readonly=True)
    work_directory = fields.Char(
        string='Working Directory', readonly=True,
        help='Directory on the Odoo server where this backup wrote its temporary files '
             '(database dump and archive) before uploading them.')

    # Verification
    verification_status = fields.Selection([
        ('not_verified', 'Not Verified'),
        ('verified', 'Verified'),
        ('failed', 'Verification Failed'),
    ], string='Verification Status', default='not_verified')
    verification_details = fields.Text(
        string='Verification Details'
    )
    
    # Computed fields
    display_name = fields.Char(
        string='Display Name',
        compute='_compute_display_name',
        store=True
    )
    
    @api.depends('config_id.name', 'start_time', 'status')
    def _compute_display_name(self):
        """Compute display name for backup job."""
        for record in self:
            if record.config_id and record.start_time:
                record.display_name = f"{record.config_id.name} - {record.start_time.strftime('%Y-%m-%d %H:%M')}"
            else:
                record.display_name = f"Backup Job #{record.id}"
    
    @api.depends('start_time', 'end_time')
    def _compute_duration(self):
        """Compute backup duration."""
        for record in self:
            if record.start_time and record.end_time:
                delta = record.end_time - record.start_time
                record.duration = delta.total_seconds()
            else:
                record.duration = 0.0

    @api.depends('duration')
    def _compute_duration_human(self):
        """Format duration as a compact human-readable string (e.g. "1h 2m 15s")."""
        for record in self:
            total = int(record.duration or 0)
            if total <= 0:
                record.duration_human = '—'
                continue
            hours, remainder = divmod(total, 3600)
            minutes, seconds = divmod(remainder, 60)
            parts = []
            if hours:
                parts.append(f"{hours}h")
            if minutes:
                parts.append(f"{minutes}m")
            if seconds or not parts:
                parts.append(f"{seconds}s")
            record.duration_human = ' '.join(parts)

    @api.depends('backup_size_mb')
    def _compute_backup_size_human(self):
        """Compute human-readable backup size (auto-scales to KB / MB / GB)."""
        for record in self:
            if record.backup_size_mb and record.backup_size_mb > 0:
                size_bytes = int(record.backup_size_mb * 1024 * 1024)
                record.backup_size_human = tools.human_size(size_bytes) or ''
            else:
                record.backup_size_human = ''
    
    # Prefixes used for every temp dir this module creates in a working
    # directory. The safety sweep keys off these to avoid touching anything else.
    _TEMP_DIR_PREFIXES = ('odoo_backup_', 'odoo_backup_dump_')

    # Marker file written inside every temp dir, naming the process that
    # created it, so the stale sweep can tell an in-progress backup (owner
    # still running) from the leftover of a killed or reloaded Odoo process.
    _TEMP_OWNER_MARKER = '.odoo_backup_owner'

    # Subdirectory of Odoo's data directory used for temporary files when the
    # system temp dir is in memory or too small. It is on the disk that already
    # holds the filestore, and Odoo can always write there.
    _DATA_DIR_WORK_SUBDIR = 'backup_tmp'

    # Last automatic choice: on disk on most Linux systems, even when /tmp is a tmpfs.
    _FALLBACK_WORK_ROOTS = ('/var/tmp',)

    # Odoo's plain SQL dumps shrink to about a quarter, or less, when
    # compressed (ZIP deflate, pg_dump --format=c).
    _SQL_COMPRESSION_RATIO = 0.25

    # Start of the message raised when no directory has room for a backup.
    _NO_ROOM_PREFIX = "Not enough space for this backup's temporary files"

    # ------------------------------------------------------------------
    # Working directory (where a backup writes its temporary files)
    # ------------------------------------------------------------------

    @api.model
    def _automatic_work_roots(self):
        """Directories tried in order when no working directory is set: the
        system temp dir, then a directory in Odoo's data dir, then /var/tmp."""
        roots = [tempfile.gettempdir()]
        data_dir = tools.config['data_dir']
        if data_dir:
            roots.append(os.path.join(data_dir, self._DATA_DIR_WORK_SUBDIR))
        roots.extend(self._FALLBACK_WORK_ROOTS)
        unique, seen = [], set()
        for root in roots:
            key = os.path.realpath(root)
            if key not in seen:
                seen.add(key)
                unique.append(root)
        return unique

    def _database_table_bytes(self):
        """Size of the tables to dump, TOAST data included and indexes excluded
        (pg_dump writes no index data), or None when it cannot be read."""
        try:
            db = odoo.sql_db.db_connect(self.database_name)
            with db.cursor() as cr:
                cr.execute("""
                    SELECT COALESCE(sum(pg_total_relation_size(oid) - pg_indexes_size(oid)), 0)
                    FROM pg_class
                    WHERE relkind = 'r'
                      AND relnamespace NOT IN ('pg_catalog'::regnamespace,
                                               'information_schema'::regnamespace)
                """)
                return int(cr.fetchone()[0])
        except Exception as error:
            _logger.warning("Could not read the size of database %s: %s", self.database_name, error)
            return None

    def _estimate_work_space(self):
        """Return ``(minimum, expected)``: bytes this backup writes at once in its working directory.

        ``minimum`` is certain: the filestore is stored uncompressed in the
        ZIP. ``expected`` adds the plain SQL dump, estimated from the size of
        the tables, and its compressed copy in the archive; it is None when
        the database size cannot be read.
        """
        filestore = 0
        if self.backup_format == 'zip' and self.include_filestore:
            path = tools.config.filestore(self.database_name)
            if os.path.isdir(path):
                filestore = directory_size(path)
        minimum = filestore
        sql = self._database_table_bytes()
        if sql is None:
            return minimum, None
        compressed = int(sql * self._SQL_COMPRESSION_RATIO)
        if self.backup_format == 'zip':
            # dump.sql exists next to the archive until the archive is complete.
            expected = sql + compressed + filestore
        else:
            expected = compressed  # pg_dump streams into the archive
        return minimum, max(expected, minimum)

    @staticmethod
    def _probe_work_directory(path, label):
        """Describe a candidate working directory, creating it when it is missing."""
        probe = {'path': path, 'label': label, 'usable': False, 'reason': '',
                 'free': 0, 'fstype': None, 'memory': False}
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            if not os.path.isdir(path):
                probe['reason'] = 'not a directory'
                return probe
            if not os.access(path, os.W_OK | os.X_OK):
                probe['reason'] = 'the Odoo user cannot write to it'
                return probe
            probe['free'] = shutil.disk_usage(path).free
        except OSError as error:
            probe['reason'] = error.strerror or str(error)
            return probe
        probe['fstype'] = filesystem_type(path)
        probe['memory'] = probe['fstype'] in MEMORY_FILESYSTEMS
        probe['usable'] = True
        return probe

    @staticmethod
    def _describe_work_directory(probe):
        """'/tmp (tmpfs, in memory, 3.9 GB free)' or '/data (cannot be used: …)'.

        The filesystem type is only known on Linux; elsewhere it is left out.
        """
        if not probe['usable']:
            return f"{probe['path']} (cannot be used: {probe['reason']})"
        return f"{probe['path']} ({_describe_filesystem(probe, ', ')}{_size(probe['free'])} free)"

    def _work_directory_plan(self):
        """Decide where this backup writes its temporary files, without raising.

        Returns a dict with the ``chosen`` probe (None when no directory has
        room for the minimum), every ``probes`` made, the ``minimum`` and
        ``expected`` sizes, whether the directory was set ``explicit``ly
        (the configuration's Working Directory or TMPDIR, used as given) and
        the ``system`` temp dir probe when the choice was automatic.

        Automatic order: a directory on disk with room for the expected size
        (the system temp dir first, so nothing changes where it works today),
        then a directory in memory with that room, then the directory on disk,
        or else the largest, that has room for the minimum.
        """
        minimum, expected = self._estimate_work_space()
        configured = (self.config_id.work_directory or '').strip()
        explicit = True
        if configured:
            candidates = [(configured, "set in the configuration")]
        elif (any(os.environ.get(name) for name in ('TMPDIR', 'TEMP', 'TMP'))
              and filesystem_type(tempfile.gettempdir()) not in MEMORY_FILESYSTEMS):
            # TMPDIR in memory is not taken as a choice: pam_tmpdir, for one,
            # sets it to /tmp/user/<uid>, inside the tmpfs.
            candidates = [(tempfile.gettempdir(), 'set by the TMPDIR environment variable')]
        else:
            explicit = False
            roots = self._automatic_work_roots()
            candidates = [(roots[0], 'the system temporary directory')]
            candidates += [(path, 'chosen automatically') for path in roots[1:]]
        need = expected if expected is not None else minimum
        probes, chosen = [], None
        for path, label in candidates:
            probe = self._probe_work_directory(path, label)
            probes.append(probe)
            if probe['usable'] and not probe['memory'] and probe['free'] >= need:
                chosen = probe  # later candidates are not even created
                break
        usable = [probe for probe in probes if probe['usable'] and probe['free'] >= minimum]
        if explicit:
            chosen = usable[0] if usable else None
        elif not chosen:
            chosen = (
                next((p for p in usable if expected is not None and p['free'] >= expected), None)
                or max(usable, key=lambda p: (not p['memory'], p['free']), default=None)
            )
        return {
            'chosen': chosen, 'probes': probes, 'minimum': minimum, 'expected': expected,
            'explicit': explicit, 'system': None if explicit else probes[0],
        }

    @staticmethod
    def _work_space_text(plan):
        """'about 3.00 Gb, at least 1.00 Gb', for the log and the check dialog."""
        minimum, expected = plan['minimum'], plan['expected']
        if expected is None:
            return (f"at least {_size(minimum)} (the database size could not be read)"
                    if minimum else "unknown (the database size could not be read)")
        text = f"about {_size(expected)}"
        if minimum:
            text += f", at least {_size(minimum)}"
        return text

    def _work_directory_notes(self, plan):
        """Why the system temp dir was passed over, and warnings about the chosen directory."""
        chosen, expected, notes = plan['chosen'], plan['expected'], []
        system = plan['system']
        if system and system is not chosen:
            if not system['usable']:
                why = f"it cannot be used: {system['reason']}"
            elif system['memory']:
                why = "it is stored in memory (tmpfs) and would use the server's RAM"
            else:
                why = f"it has only {_size(system['free'])} free"
            notes.append(f"The system temporary directory {system['path']} was not used: {why}.")
        if chosen['memory']:
            notes.append(f"Warning: {chosen['path']} is stored in memory (tmpfs): this backup's "
                         f"temporary files use the server's RAM. Set a Working Directory on disk "
                         f"in the backup configuration.")
        if expected is not None and chosen['free'] < expected:
            notes.append(f"Warning: {chosen['path']} may not have enough free space for this "
                         f"backup. Free up space, or set a Working Directory with more room.")
        return notes

    def _work_directory_report(self, plan):
        """Lines explaining a plan, for the job log."""
        lines = [f"Temporary files of this backup need {self._work_space_text(plan)}."]
        chosen = plan['chosen']
        if chosen:
            lines.append(f"Working directory: {self._describe_work_directory(chosen)}, {chosen['label']}.")
            lines += self._work_directory_notes(plan)
        return lines

    def _work_directory_check_values(self, plan):
        """Values of the Check Working Directory dialog for a plan."""
        chosen = plan['chosen']
        values = {'space_needed': self._work_space_text(plan)}
        if not chosen:
            first = plan['probes'][0]
            if plan['explicit'] and not first['usable']:
                values.update(
                    state='no_room',
                    headline=f"The working directory {first['path']} ({first['label']}) cannot be "
                             f"used: {first['reason']}.",
                    details="Fix the path in the Working Directory field, or leave it empty to "
                            "let the module choose.")
            else:
                places = '\n'.join(f"- {self._describe_work_directory(p)}" for p in plan['probes'])
                values.update(
                    state='no_room',
                    headline="No directory has enough free space for this backup's temporary "
                             "files: the next backup would fail before starting.",
                    details=f"Directories checked:\n{places}\n\nFree up space, or set a Working "
                            f"Directory on a disk with enough room.")
            return values
        notes = self._work_directory_notes(plan)
        warned = any(note.startswith('Warning:') for note in notes)
        label = chosen['label']
        values.update(
            state='warning' if warned else 'ready',
            headline=f"The next backup will write its temporary files to {chosen['path']}.",
            work_directory=chosen['path'],
            chosen_by=label[:1].upper() + label[1:],
            filesystem=_describe_filesystem(chosen) or 'Not detected (only detected on Linux)',
            free_space=_size(chosen['free']),
            details='\n'.join(notes) or False,
        )
        return values

    def _no_room_message(self, plan):
        minimum = _size(plan['minimum'])
        places = '; '.join(self._describe_work_directory(probe) for probe in plan['probes'])
        if plan['explicit'] and not plan['probes'][0]['usable']:
            probe = plan['probes'][0]
            return (f"{self._NO_ROOM_PREFIX}: the working directory {probe['path']} "
                    f"({probe['label']}) cannot be used: {probe['reason']}.")
        return (f"{self._NO_ROOM_PREFIX}: it needs at least {minimum}, and no directory has "
                f"that much free space: {places}. Free up space, or set a Working Directory "
                f"on a disk with enough room in the backup configuration (Database Settings tab).")

    def _choose_work_directory(self):
        """Choose and record the directory for this backup's temporary files.

        Raises before any file is written when no directory has room for the
        minimum this backup certainly needs.
        """
        plan = self._work_directory_plan()
        for line in self._work_directory_report(plan):
            self._log(line)
        if not plan['chosen']:
            raise UserError(self._no_room_message(plan))
        self.work_directory = plan['chosen']['path']
        return plan

    @api.model_create_multi
    def create(self, vals_list):
        # Custom PostgreSQL dumps never contain file-backed attachments.
        vals_list = [
            dict(vals, include_filestore=False) if vals.get('backup_format') == 'dump' else vals
            for vals in vals_list
        ]
        return super().create(vals_list)

    def _process_backup(self):
        """
        Process the backup job.

        This is the main method that orchestrates the entire backup process.
        Owns the lifecycle of the temporary directory end-to-end so the outer
        finally block can always clean it up, no matter where (or how) a
        nested step fails.
        """
        self.ensure_one()

        # Safety net: remove leftover temp dirs from previous runs that were
        # killed (SIGKILL/OOM/restart, or an Odoo reload after a cron time
        # limit) before their own finally could run. Runs before we allocate
        # this run's temp dir, so a retry of an interrupted backup reclaims
        # the space that run used instead of needing twice as much.
        self._cleanup_stale_temp_files()

        require_backup_admin(self)
        self.write({'status': 'running', 'start_time': fields.Datetime.now()})
        self._log("Starting backup process")

        # A PostgreSQL custom dump never contains a filestore, including when
        # a job is created directly rather than through a backup configuration.
        if self.backup_format == 'dump':
            self.include_filestore = False

        # Generate backup filename (no I/O, safe before mkdtemp)
        self.backup_filename = self._generate_backup_filename()

        temp_dir = None
        try:
            # Choose where the temporary files go before writing any: the
            # system temp dir may be in RAM (tmpfs) or too small for this
            # backup, and failing now costs seconds instead of a whole dump.
            self._choose_work_directory()

            # Allocate the temp dir up front so the outer finally always owns
            # it, whichever nested step fails.
            temp_dir = tempfile.mkdtemp(prefix='odoo_backup_', dir=self.work_directory)
            self._mark_temp_dir_owner(temp_dir)

            # Create backup file inside our temp dir
            backup_file_path = self._create_backup_file(temp_dir)

            # Get backup file size and store as MB with sub-MB precision (Float)
            size_bytes = os.path.getsize(backup_file_path)
            self.backup_size_mb = size_bytes / (1024 * 1024)
            self._log(f"Backup file created: {backup_file_path} ({tools.human_size(size_bytes)})")

            # Verification is optional, but an empty backup can never be
            # uploaded or reported as successful.
            if size_bytes == 0:
                raise UserError("Backup file is empty (the dump produced no output).")

            # Verify backup integrity if enabled
            if self.config_id.verify_backups:
                self._verify_backup_integrity(backup_file_path)

            # Odoo 18 supports Python 3.10, before hashlib.file_digest existed.
            digest = hashlib.sha256()
            with open(backup_file_path, 'rb') as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    digest.update(chunk)
            self.backup_sha256 = digest.hexdigest()

            # Upload to storage providers, saving first what is about to be
            # sent so a stopped process does not cost a second backup.
            self._record_upload_start(backup_file_path)
            provider_results = self._upload_to_providers(backup_file_path)
            self.provider_results = self._serialize_provider_results(provider_results)

            # Determine final status
            successful_uploads = sum(1 for r in provider_results.values() if r.get('success'))
            total_providers = len(self.config_id.all_providers)

            if successful_uploads == 0:
                # All uploads failed
                self.status = 'error'
                self.error_message = "All storage provider uploads failed"
                success = False
            elif successful_uploads < total_providers:
                # Some uploads failed
                self.status = 'warning'
                self.error_message = f"Only {successful_uploads}/{total_providers} provider uploads succeeded"
                success = True  # Partial success
            else:
                # All uploads succeeded
                self.status = 'success'
                success = True

            self.end_time = fields.Datetime.now()
            self._log(f"Backup process completed with status: {self.status}")

            return {
                'success': success,
                'message': self.error_message or 'Backup completed successfully',
                'backup_job': self,
                'provider_results': provider_results
            }
        except Exception as e:
            error_message = self._format_backup_error(e)
            self.status = 'error'
            self.end_time = fields.Datetime.now()
            self.error_message = error_message
            self._log(f"Backup process failed: {error_message}")

            return {
                'success': False,
                'message': error_message,
                'backup_job': self
            }
        finally:
            # Always clean up the temporary directory and its contents.
            # Uses _safe_rmtree so a failure to remove is logged (not silently
            # swallowed by ignore_errors=True) but never masks the original
            # exception by re-raising.
            self._safe_rmtree(temp_dir, label='backup temp dir')
    
    # Job values a recovered upload restores: everything _process_backup
    # records about the archive before uploading it.
    _UPLOAD_FIELDS = (
        'backup_filename', 'backup_format', 'include_filestore', 'backup_size_mb', 'backup_sha256',
        'verification_status', 'verification_details', 'work_directory',
    )

    def _upload_record_cursor(self):
        """A cursor of its own, so the record is committed while the job stays locked."""
        return Registry(self.env.cr.dbname).cursor()

    def _record_upload_start(self, backup_file_path):
        """Commit what this attempt is about to upload (see backup.job.upload).

        Only attempts started by the queue are recorded: only the queue
        starts an attempt again after its process stopped. A failure here is
        logged and the backup goes on, as it did before this record existed.
        """
        self.ensure_one()
        if not self.env.context.get('backup_queue_attempt'):
            return
        values = {}
        for name in self._UPLOAD_FIELDS:
            value = self[name]
            if self._fields[name].type == 'datetime':
                value = fields.Datetime.to_string(value) if value else False
            values[name] = value
        info = {'size_bytes': os.path.getsize(backup_file_path), 'job': values}
        try:
            with self._upload_record_cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                env['backup.job.upload'].create({
                    'job_id': self.id, 'attempt': self.attempt_count,
                    'filename': self.backup_filename, 'info': json.dumps(info),
                })
                cr.commit()
        except Exception as error:
            _logger.exception("Backup job %s: could not record the upload before it started", self.id)
            self._log(f"Could not record the upload before it started ({error}): if this attempt "
                      f"stops, the next one makes a new backup.")

    def _recover_stopped_upload(self):
        """Look at each destination for the file a stopped attempt was uploading.

        Uses the record that attempt committed before its upload (see
        backup.job.upload). A copy with the recorded name and size is
        complete: every destination writes under a temporary name or makes the
        file visible only once whole. It is recorded as the outcome of this
        job, so retention sees it, and no new backup is made. A copy of
        another size is a truncated upload of this same file and is deleted,
        and so are its partial files.

        Returns the job result when at least one destination holds the file
        (status ``warning`` when not all do), or None when none does: the
        queue then starts the backup again or gives up, as before.
        """
        self.ensure_one()
        Upload = self.env['backup.job.upload'].sudo()
        record = Upload.search([('job_id', '=', self.id)], limit=1)
        if not record:
            return None
        filename = record.filename
        try:
            info = json.loads(record.info or '{}')
            size = int(info['size_bytes'])
            values = dict(info['job'])
            validate_filename(filename)
        except (ValueError, TypeError, KeyError) as error:
            self._log(f"Ignoring an unreadable record of the stopped upload: {error}")
            Upload.search([('job_id', '=', self.id)]).unlink()
            return None
        self._log(f"Looking for {filename} ({tools.human_size(size)}), which attempt "
                  f"{record.attempt} was uploading, at each destination")
        results = {}
        for provider in self.config_id.all_providers:
            key = f'{provider._name}:{provider.id}'
            try:
                copies = [backup for backup in provider.list_backups(prefix=filename)
                          if backup.get('filename') == filename]
            except Exception as error:
                self._log(f"Could not look for it on {provider.name}: {error}")
                results[key] = {'success': False, 'provider_name': provider.name, 'metadata': {},
                                'message': f"Could not check whether the stopped attempt finished "
                                           f"this upload: {error}"}
                continue
            complete = next((copy for copy in copies if copy.get('size_bytes') == size), None)
            for copy in copies:
                if copy is complete:
                    continue
                outcome = provider.delete_backup(filename, backup_info=copy)
                self._log(f"{provider.name}: deleted a truncated copy of {filename} "
                          f"({_size(copy.get('size_bytes') or 0)})" if outcome.get('success') else
                          f"{provider.name}: could not delete a truncated copy of {filename}: "
                          f"{outcome.get('message')}")
            try:
                removed = provider.discard_partial_upload(filename)
                if removed:
                    self._log(f"{provider.name}: removed {removed} unfinished upload(s) of {filename}")
            except Exception as error:
                self._log(f"{provider.name}: could not remove the unfinished upload of {filename}: {error}")
            if complete:
                self._log(f"{provider.name}: found the complete file, uploaded before the process stopped")
                results[key] = {'success': True, 'provider_name': provider.name, 'metadata': complete,
                                'recovered': True,
                                'message': "Uploaded by the stopped attempt and found complete."}
            else:
                self._log(f"{provider.name}: the stopped attempt did not finish this upload")
                results[key] = {'success': False, 'provider_name': provider.name, 'metadata': {},
                                'message': "The Odoo process stopped before this upload finished."}
        Upload.search([('job_id', '=', self.id)]).unlink()
        found = sum(1 for result in results.values() if result['success'])
        if not found:
            return None
        total = len(self.config_id.all_providers)
        values.update({
            'provider_results': self._serialize_provider_results(results),
            'end_time': fields.Datetime.now(),
            'status': 'success' if found == total else 'warning',
            'error_message': False if found == total else (
                f"Only {found}/{total} provider uploads succeeded: the Odoo process stopped during "
                f"the upload, and the backup was not made again because its temporary file was gone."),
        })
        self.write(values)
        self._log(f"Recorded the backup the stopped attempt uploaded ({found}/{total} destinations); "
                  f"no new backup was made.")
        return {
            'success': True,
            'message': self.error_message or 'Backup completed successfully',
            'backup_job': self,
            'provider_results': results,
        }

    def _generate_backup_filename(self):
        """Generate backup filename based on template."""
        template = self.config_id.backup_name_template or '{database}_{timestamp}.{format}'
        
        # Prepare template variables
        timestamp = datetime.datetime.now().strftime('%Y_%m_%d_%H_%M_%S_%f')
        variables = {
            'database': self.database_name,
            'timestamp': timestamp,
            'format': self.backup_format,
            'config': self.config_id.name,
        }
        
        # Replace variables in template
        filename = template.format(**variables)
        
        # Sanitize filename
        filename = self._sanitize_filename(filename)
        stem, extension = os.path.splitext(filename)
        filename = f'{stem}_{uuid.uuid4().hex[:12]}{extension}'
        return validate_filename(filename)
    
    def _sanitize_filename(self, filename):
        """Sanitize filename to be safe for all filesystems."""
        # Remove or replace invalid characters
        filename = re.sub(r'[<>:"/\\|?*]', '_', filename)
        # Remove multiple consecutive underscores
        filename = re.sub(r'_+', '_', filename)
        # Trim underscores from ends
        filename = filename.strip('_')
        return filename
    
    def _create_backup_file(self, temp_dir):
        """Create the actual backup file inside `temp_dir`.

        The caller owns `temp_dir` and is responsible for its cleanup (see
        _process_backup), so this method does not create or remove it.
        """
        self._log(f"Creating {self.backup_format.upper()} backup of database: {self.database_name}")

        backup_file_path = os.path.join(temp_dir, self.backup_filename)
        try:
            descriptor = os.open(backup_file_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, 'wb') as backup_file:
                self._create_database_dump(backup_file)

            self._log(f"Backup file created successfully: {backup_file_path}")
            return backup_file_path
        except Exception as e:
            raise UserError(f"Failed to create backup file: {self._format_backup_error(e)}")

    def _format_backup_error(self, e):
        """Produce a concise, human-readable message for backup errors.

        `shutil.copytree` raises `shutil.Error` with a list of per-file
        (src, dst, why) tuples — stringifying it dumps the whole list into
        the email body. Detect common root causes (disk full, permissions)
        and fall back to a length-capped string for everything else.
        """
        msg = str(e)
        if isinstance(e, UserError) and msg.startswith(self._NO_ROOM_PREFIX):
            return msg  # already explained by _choose_work_directory
        work_dir = (self.work_directory if self else None) or tempfile.gettempdir()
        if 'No space left on device' in msg or 'Errno 28' in msg:
            if filesystem_type(work_dir) in MEMORY_FILESYSTEMS:
                advice = (f"{work_dir} is stored in memory (tmpfs), so its size is limited by "
                          f"the server's RAM. Set a Working Directory on disk in the backup "
                          f"configuration, or start Odoo with TMPDIR pointing to a directory "
                          f"on disk, then retry.")
            else:
                advice = (f"Free up space there, or set a Working Directory with more free "
                          f"space in the backup configuration, then retry.")
            return (f"No space left on device while writing temporary files in "
                    f"{work_dir}. {advice}")
        if 'Permission denied' in msg or 'Errno 13' in msg:
            return (f"Permission denied while writing temporary files. "
                    f"Check that the Odoo user can write to {work_dir} and to the "
                    f"configured local backup paths.")
        # Generic fallback: cap length so the email stays readable
        max_len = 500
        if len(msg) > max_len:
            return msg[:max_len] + ' … (message truncated)'
        return msg
    
    @staticmethod
    def _is_odoo_sh():
        """Detect whether we are running on an Odoo.sh instance.

        Odoo.sh exposes its platform-managed daily backup as a
        ``backup.daily`` directory in the instance's working directory (and
        in the home directory). That directory does not exist on self-hosted
        deployments, so its presence is a reliable Odoo.sh signal. This is the
        same detection the Full edition uses to switch to its native Odoo.sh
        backup source.
        """
        bases = [os.getcwd(), os.path.expanduser('~')]
        for base in bases:
            try:
                if os.path.isdir(os.path.join(base, 'backup.daily')):
                    return True
            except OSError:
                continue
        return False

    def _create_database_dump(self, stream):
        """
        Create database dump.

        Uses an internal implementation compatible with Odoo 18's
        ``odoo.service.db.dump_db``. A full database dump can be produced even
        when web database management is disabled via ``list_db = False``.
        Authorization is therefore enforced against backup-admin membership.
        """
        require_backup_admin(self)

        # Odoo.sh guard: the platform revokes the tenant role's read access to
        # pg_settings (CVE-2024-7348 hardening), so pg_dump aborts and would
        # otherwise produce an empty/corrupt dump silently. The Lite edition
        # does not implement the Odoo.sh backup path. Fail fast with a clear
        # message instead of shipping a broken backup.
        if self._is_odoo_sh():
            raise UserError(
                "Database Ultimate Backup Lite cannot create backups on Odoo.sh.\n\n"
                "Odoo.sh blocks pg_dump for tenant databases, so a reliable dump "
                "cannot be produced here. Native Odoo.sh backup support is "
                "available in Database Ultimate Backup (Full), which reads "
                "Odoo.sh's daily backup directly. Please upgrade to back up an "
                "Odoo.sh instance."
            )

        self._log(f"Creating {self.backup_format} dump of database: {self.database_name}")

        try:
            self._dump_db(
                self.database_name, stream, self.backup_format,
                with_filestore=self.include_filestore,
            )
            self._log("Database dump created successfully")
        except Exception as e:
            self._log(f"Database dump failed: {str(e)}")
            raise UserError(f"Database backup failed: {str(e)}")

    # ------------------------------------------------------------------
    # Internal dump helpers (compatible with odoo.service.db.dump_db)
    # ------------------------------------------------------------------

    def _dump_db_manifest(self, cr):
        """Generate the manifest dict for a ZIP backup.

        Matches the layout from ``odoo.service.db.dump_db_manifest``.
        """
        pg_version = "%d.%d" % divmod(cr._obj.connection.server_version / 100, 100)
        cr.execute("SELECT name, latest_version FROM ir_module_module WHERE state = 'installed'")
        modules = dict(cr.fetchall())
        return {
            'odoo_dump': '1',
            'db_name': cr.dbname,
            'version': odoo.release.version,
            'version_info': odoo.release.version_info,
            'major_version': odoo.release.major_version,
            'pg_version': pg_version,
            'modules': modules,
        }

    def _dump_db(self, db_name, stream, backup_format='zip', with_filestore=True):
        """Dump *db_name* into the file-like *stream*.

        Based on ``odoo.service.db.dump_db``, with direct filestore streaming for
        ZIP backups. Backups work regardless of the ``list_db`` setting.
        """
        if backup_format not in ('zip', 'dump'):
            raise ValueError(f"unknown backup_format: {backup_format!r}")
        if not exp_db_exist(db_name):
            raise ValueError(f"Database {db_name!r} doesn't exist")

        _logger.info(
            'DUMP DB: %s format %s %s filestore', db_name, backup_format,
            'with' if backup_format == 'zip' and with_filestore else 'without',
        )

        cmd = [find_pg_tool('pg_dump'), '--no-owner', db_name]
        env = exec_pg_environ()

        if backup_format == 'zip':
            # Manual mkdtemp + try/finally instead of `with TemporaryDirectory()`:
            # if rmtree fails (e.g. disk full mid-write leaves partial state),
            # TemporaryDirectory.__exit__ swallows the rmtree error and leaks
            # the directory under /tmp. _safe_rmtree logs the failure reason,
            # then retries with ignore_errors so we still clean up what we can.
            #
            # The temp dir holds only dump.sql + manifest.json (small). When
            # requested, _write_backup_zip streams the filestore from its live
            # location rather than copying it here first.
            # Odoo's stock dump copies the filestore into the temp dir before
            # zipping, which makes it exist twice on disk at peak (a full copy
            # under /tmp *and* inside the growing zip). On a shared/contended
            # disk that doubled footprint is exactly what runs /tmp out of space.
            dump_dir = tempfile.mkdtemp(prefix='odoo_backup_dump_', dir=self.work_directory or None)
            self._mark_temp_dir_owner(dump_dir)
            try:
                # Generate manifest
                with open(os.path.join(dump_dir, 'manifest.json'), 'w', encoding='utf-8') as fh:
                    db = odoo.sql_db.db_connect(db_name)
                    with db.cursor() as cr:
                        json.dump(self._dump_db_manifest(cr), fh, indent=4)

                # Run pg_dump -> dump.sql (kept in the temp dir)
                cmd.insert(-1, '--file=' + os.path.join(dump_dir, 'dump.sql'))
                result = subprocess.run(
                    cmd, env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                if result.returncode != 0:
                    err = result.stderr.decode(errors='replace').strip()
                    raise UserError(
                        "pg_dump failed (exit %d): %s"
                        % (result.returncode, err or "no error output")
                    )

                # Build the zip directly into the output stream
                self._write_backup_zip(stream, dump_dir, db_name, with_filestore)
            finally:
                self._safe_rmtree(dump_dir, label='dump_dir')
        else:
            cmd.insert(-1, '--format=c')
            # stderr uses a file so it cannot block a large stdout stream.
            with tempfile.TemporaryFile() as stderr_file:
                proc = subprocess.Popen(
                    cmd, env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=stderr_file,
                )
                try:
                    shutil.copyfileobj(proc.stdout, stream)
                except BaseException:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    raise
                finally:
                    proc.stdout.close()
                returncode = proc.wait()
                if returncode != 0:
                    stderr_file.seek(0)
                    err = stderr_file.read().decode(errors='replace').strip()
                    raise UserError(
                        "pg_dump failed (exit %d): %s"
                        % (returncode, err or "no error output")
                    )

    def _write_backup_zip(self, stream, dump_dir, db_name, with_filestore=True):
        """Write a restore-compatible backup zip into *stream*.

        Layout matches Odoo's ``dump`` so the archive restores
        through the standard path: ``dump.sql`` first (so a restore can read it
        without scanning the whole archive — the ordering Odoo's ``fnct_sort``
        guarantees), then ``manifest.json``. When requested, filestore entries
        appear under ``filestore/`` and are read from their live location.

        Compression strategy: dump.sql and manifest.json are DEFLATEd (text,
        compresses well). Filestore entries are STOREd: attachments are
        already-compressed binaries (images, PDFs, ...) where DEFLATE costs a
        lot of CPU for negligible size gain. zipfile reads both methods
        transparently on restore, so this is purely a cost-side change.

        allowZip64 is mandatory: real filestores routinely exceed the 4 GiB
        ZIP32 limit.
        """
        filestore = odoo.tools.config.filestore(db_name) if with_filestore else None
        with zipfile.ZipFile(
            stream, 'w', compression=zipfile.ZIP_STORED, allowZip64=True,
        ) as zf:
            self._zip_add_file(zf, os.path.join(dump_dir, 'dump.sql'), 'dump.sql',
                               compress_type=zipfile.ZIP_DEFLATED)
            self._zip_add_file(zf, os.path.join(dump_dir, 'manifest.json'), 'manifest.json',
                               compress_type=zipfile.ZIP_DEFLATED)
            if not with_filestore or not os.path.exists(filestore):
                return
            # Count files no attachment uses (log only, the archive is unchanged).
            usage = self._filestore_usage(db_name)
            filestore_root = os.path.realpath(filestore)
            for dirpath, _dirnames, filenames in os.walk(filestore):
                for fname in filenames:
                    fpath = os.path.join(dirpath, fname)
                    arcname = os.path.join(
                        'filestore', os.path.relpath(fpath, filestore),
                    )
                    real_fpath = os.path.realpath(fpath)
                    try:
                        if (not os.path.isfile(real_fpath) or
                                os.path.commonpath((filestore_root, real_fpath)) != filestore_root):
                            continue
                    except ValueError:
                        continue
                    try:
                        size = self._zip_add_file(zf, real_fpath, arcname)
                    except FileNotFoundError:
                        # The attachment was unlinked (gc/vacuum) between
                        # os.walk listing it and us reading it. It is no longer
                        # referenced, so skipping keeps the archive consistent
                        # with the freshly dumped database.
                        _logger.warning(
                            "Skipping filestore file removed mid-backup: %s",
                            fpath,
                        )
                        continue
                    if usage is not None:
                        usage.add(os.path.relpath(fpath, filestore), size)
            if usage is not None:
                self._log(usage.summary())

    def _filestore_usage(self, db_name):
        """Return a FilestoreUsage for *db_name*, or None when its attachments can't be read.

        Read through a new cursor, right before the filestore is zipped, so
        attachments committed while pg_dump ran count as used. The figures
        are informational and must never fail the backup.
        """
        try:
            with odoo.sql_db.db_connect(db_name).cursor() as cr:
                cr.execute("SELECT DISTINCT store_fname FROM ir_attachment "
                           "WHERE store_fname IS NOT NULL")
                return FilestoreUsage(name for name, in cr.fetchall())
        except Exception:
            _logger.warning("Could not read the attachments of %s to count unused "
                            "filestore files", db_name, exc_info=True)
            return None
    
    _ZIP_COPY_BUFFER = 1024 * 1024

    @classmethod
    def _zip_add_file(cls, zf, path, arcname, compress_type=None):
        """``ZipFile.write`` with a 1 MiB copy buffer instead of its fixed 8 KiB.

        Same entry (name, timestamp, permissions, ZIP64 when needed), in far
        fewer read and write calls on a filestore of many gigabytes.
        """
        zinfo = zipfile.ZipInfo.from_file(
            path, arcname, strict_timestamps=getattr(zf, '_strict_timestamps', True))
        zinfo.compress_type = zf.compression if compress_type is None else compress_type
        with open(path, 'rb') as source, zf.open(zinfo, 'w') as target:
            shutil.copyfileobj(source, target, cls._ZIP_COPY_BUFFER)
        return zinfo.file_size

    def _verify_backup_integrity(self, backup_file_path):
        """Verify backup file integrity."""
        self._log("Verifying backup integrity")
        
        try:
            # Basic file checks
            if not os.path.exists(backup_file_path):
                raise UserError("Backup file does not exist")
            
            file_size = os.path.getsize(backup_file_path)
            if file_size == 0:
                raise UserError("Backup file is empty")
            
            # Format-specific verification
            if self.backup_format == 'zip':
                self._verify_zip_backup(backup_file_path)
            else:
                self._verify_dump_backup(backup_file_path)
            
            self.verification_status = 'verified'
            self.verification_details = f"Backup verified successfully. File size: {tools.human_size(file_size)}"
            self._log("Backup integrity verification passed")
        except Exception as e:
            self.verification_status = 'failed'
            self.verification_details = f"Verification failed: {e}"
            self._log(f"Backup integrity verification failed: {e}")
            raise UserError(f"Backup verification failed: {e}")
    
    def _verify_zip_backup(self, backup_file_path):
        """Verify ZIP backup integrity."""
        try:
            with zipfile.ZipFile(backup_file_path, 'r') as zip_file:
                # Test ZIP file integrity
                damaged = zip_file.testzip()
                if damaged is not None:
                    raise UserError('ZIP integrity check failed for: %s' % damaged)
                
                # Check required files
                file_list = zip_file.namelist()
                if 'dump.sql' not in file_list:
                    raise UserError("ZIP backup missing dump.sql file")
                
                if zip_file.getinfo('dump.sql').file_size == 0:
                    raise UserError('ZIP backup contains an empty SQL dump')

                if 'manifest.json' not in file_list:
                    raise UserError("ZIP backup missing manifest.json file")
                
                # Validate manifest
                with zip_file.open('manifest.json') as manifest_file:
                    manifest = json.loads(manifest_file.read().decode())
                    if manifest.get('db_name') != self.database_name:
                        raise UserError("Manifest database name mismatch")
        except zipfile.BadZipFile:
            raise UserError("Backup file is not a valid ZIP archive")
    
    def _verify_dump_backup(self, backup_file_path):
        """Parse the entire archive without connecting to or restoring any database."""
        result = subprocess.run(
            [find_pg_tool('pg_restore'), '--no-owner', '--file=' + os.devnull, backup_file_path],
            env=exec_pg_environ(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        if result.returncode:
            raise UserError("PostgreSQL archive validation failed: %s" %
                            result.stderr.decode(errors='replace')[:500])
    
    def _upload_to_providers(self, backup_file_path):
        """Upload backup to all configured storage providers."""
        providers = self.config_id.all_providers
        return self._upload_to_providers_sequential(backup_file_path, providers)
    
    def _upload_to_providers_sequential(self, backup_file_path, providers):
        """Upload to providers sequentially."""
        results = {}
        
        for provider in providers:
            self._log(f"Uploading to provider: {provider.name}")
            
            try:
                result = provider.upload_backup(backup_file_path, self.backup_filename)
                results[f'{provider._name}:{provider.id}'] = result
                
                if result.get('success'):
                    self._log(f"Upload to {provider.name} successful")
                else:
                    self._log(f"Upload to {provider.name} failed: {result.get('message', 'Unknown error')}")
            except Exception as e:
                error_msg = f"Upload to {provider.name} failed with exception: {e}"
                self._log(error_msg)
                results[f'{provider._name}:{provider.id}'] = {
                    'success': False,
                    'message': str(e),
                    'metadata': {}
                }
        
        return results
    
    def _serialize_provider_results(self, provider_results):
        """Serialize provider results to JSON, handling datetime objects."""
        def datetime_serializer(obj):
            """JSON serializer function for datetime objects."""
            if isinstance(obj, datetime.datetime):
                return obj.isoformat()
            elif isinstance(obj, datetime.date):
                return obj.isoformat()
            raise TypeError(f"Object of type {type(obj)} is not JSON serializable")
        
        try:
            return json.dumps(provider_results, indent=2, default=datetime_serializer)
        except Exception as e:
            # Fallback - convert to string representation
            _logger.warning("Failed to serialize provider results to JSON: %s", str(e))
            return str(provider_results)
    
    def _log(self, message):
        """Add entry to backup job log."""
        timestamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        log_entry = f"[{timestamp}] {message}"
        
        if self.log_entries:
            self.log_entries += f"\n{log_entry}"
        else:
            self.log_entries = log_entry
        
        # Also log to system logger
        _logger.info("Backup Job %d: %s", self.id, message)

    @staticmethod
    def _safe_rmtree(path, label='temp dir'):
        """Remove a directory tree, logging the reason if it can't be fully
        removed, then retrying with ignore_errors=True so we never leave
        behind a partially-cleaned path *and* never mask the original
        exception by re-raising from a finally block.
        """
        if not path or not os.path.exists(path):
            return
        try:
            shutil.rmtree(path)
        except Exception as e:
            _logger.warning(
                "Could not fully remove %s %s: %s — retrying with ignore_errors",
                label, path, e,
            )
            shutil.rmtree(path, ignore_errors=True)
            if os.path.exists(path):
                _logger.error("Leaked %s: %s still exists after cleanup", label, path)

    @classmethod
    def _mark_temp_dir_owner(cls, path):
        """Record in the temp dir which process created it (owner marker).

        The stale sweep uses it to keep the dirs of backups that are still
        running, however long they take, and to reclaim at once those of a
        process that is gone: killed (SIGKILL, OOM), restarted, or re-executed
        by an Odoo reload with the same PID, which the process token reveals.
        """
        pid = os.getpid()
        owner = {'pid': pid, 'token': process_token(), 'origin': process_origin()}
        try:
            owner['started'] = psutil.Process(pid).create_time()
        except psutil.Error:
            pass  # the sweep then cannot rule out a reused PID, and waits longer
        try:
            with open(os.path.join(path, cls._TEMP_OWNER_MARKER), 'w', encoding='utf-8') as fh:
                json.dump(owner, fh)
        except OSError as e:
            # Never fail a backup over the marker; the sweep falls back to
            # age-based cleanup for dirs without one.
            _logger.warning("Could not write owner marker in %s: %s", path, e)

    @staticmethod
    def _pid_is_alive(pid):
        """Return True if a process with this PID currently exists."""
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exists but owned by another user
        except OSError:
            return False
        return True

    @classmethod
    def _temp_dir_owner_state(cls, path):
        """Tell whether the backup that created this temp path may still be running.

        Returns:
        - ``'alive'``: its process is running (another thread of this one, or
          another worker on this host);
        - ``'dead'``: its process is gone, its PID now belongs to a later
          process, or it is this PID before an Odoo reload (other token);
        - ``'unverified'``: the owner cannot be checked from here: another
          host or container sharing the temp dir, or a PID-only marker from
          an earlier version that names a running process;
        - ``'unknown'``: no readable marker (a plain file, a dir whose marker
          is not written yet, or the leftover of a pre-marker version).
        """
        try:
            with open(os.path.join(path, cls._TEMP_OWNER_MARKER), encoding='utf-8') as fh:
                owner = json.loads(fh.read())
        except (OSError, ValueError):
            return 'unknown'
        if type(owner) is int:
            # PID-only marker of an earlier version. Backups of this process
            # write a token, so one naming this PID is from a previous run.
            if owner <= 0 or owner == os.getpid() or not cls._pid_is_alive(owner):
                return 'unknown'
            return 'unverified'
        if not isinstance(owner, dict):
            return 'unknown'
        pid, started = owner.get('pid'), owner.get('started')
        if type(pid) is not int or pid <= 0:
            return 'unknown'
        if owner.get('origin') != process_origin():
            return 'unverified'  # its PIDs mean nothing in this namespace
        if pid == os.getpid():
            return 'alive' if owner.get('token') == process_token() else 'dead'
        try:
            process = psutil.Process(pid)
            if process.status() == psutil.STATUS_ZOMBIE:
                return 'dead'
            current = process.create_time()
        except psutil.NoSuchProcess:
            return 'dead'
        except psutil.Error:
            return 'unverified'
        if not isinstance(started, (int, float)):
            return 'unverified'
        # Another start time means the PID was reused by a later process.
        return 'alive' if abs(current - started) < 1 else 'dead'

    @api.model
    def _temp_sweep_roots(self):
        """Every directory where backups may have left temporary files: the
        automatic candidates, the configured working directories and those
        recorded on jobs (a working directory may have been changed since)."""
        roots = list(self._automatic_work_roots())
        configs = self.env['backup.config'].sudo().with_context(active_test=False).search(
            [('work_directory', '!=', False)])
        roots.extend(configs.mapped('work_directory'))
        self.flush_model(['work_directory'])
        self.env.cr.execute("SELECT DISTINCT work_directory FROM backup_job WHERE work_directory IS NOT NULL")
        roots.extend(row[0] for row in self.env.cr.fetchall())
        unique, seen = [], set()
        for root in roots:
            root = (root or '').strip()
            if root and os.path.isabs(root) and os.path.realpath(root) not in seen:
                seen.add(os.path.realpath(root))
                unique.append(root)
        return unique

    @api.model
    def _cleanup_stale_temp_files(self, max_age_seconds=2 * 3600,
                                  hard_max_age_seconds=24 * 3600):
        """Sweep the working directories for leftover backup temp dirs and
        remove the ones that no longer belong to a running backup.

        This is the safety net for cases the per-run try/finally can't cover:
        the worker getting SIGKILL'd by the OOM killer, Odoo reloading itself
        when a cron thread passes its time limit (same PID, new process
        token), an Odoo restart in the middle of a long filestore copy, or
        shutil.rmtree silently failing under disk pressure with
        ignore_errors=True.

        Each path is handled by the state of its owner (``_temp_dir_owner_state``):
        - ``alive``: kept, however long the backup takes;
        - ``dead``: removed at once, so a retried backup finds the space its
          interrupted run used;
        - ``unverified``: removed once older than ``hard_max_age_seconds``;
        - ``unknown``: removed once older than ``max_age_seconds``.
        """
        now = time.time()
        # 'odoo_backup_*' also matches 'odoo_backup_dump_*': visit each path once.
        paths = {
            path for root in self._temp_sweep_roots()
            for prefix in self._TEMP_DIR_PREFIXES
            for path in glob.glob(os.path.join(glob.escape(root), prefix + '*'))
        }
        removed = []
        for path in sorted(paths):
            try:
                state = self._temp_dir_owner_state(path)
                if state == 'alive':
                    continue
                if state != 'dead':
                    max_age = hard_max_age_seconds if state == 'unverified' else max_age_seconds
                    if now - os.path.getmtime(path) < max_age:
                        continue
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.unlink(path)
                if not os.path.exists(path):
                    removed.append(path)
            except FileNotFoundError:
                continue  # removed meanwhile by its owner or another sweep
            except Exception as e:
                _logger.warning(
                    "Could not remove stale backup temp path %s: %s", path, e,
                )
        if removed:
            _logger.info(
                "Backup temp sweep removed %d stale path(s): %s",
                len(removed), ', '.join(removed),
            )

    def retry_backup(self):
        require_backup_admin(self)
        self.ensure_one()
        if self.status not in ('error', 'warning'):
            raise UserError("Can only retry failed or warning backups")
        # Keep the failed run and its evidence instead of rewriting its history.
        return self.config_id.create_backup()
    
    def view_provider_results(self):
        """View detailed provider results."""
        self.ensure_one()
        
        if not self.provider_results:
            raise UserError("No provider results available")
        
        try:
            results = json.loads(self.provider_results)
            formatted_results = json.dumps(results, indent=2)
        except:
            formatted_results = self.provider_results
        
        return {
            'type': 'ir.actions.act_window',
            'name': 'Provider Results',
            'res_model': 'backup.job',
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'new',
            'context': {
                'default_provider_results': formatted_results,
            },
        }


    # A backup whose Odoo process stops mid-run (time limit, memory limit,
    # restart) leaves no error behind: it is started again until it has been
    # started this many times, then marked as failed. Backups that fail with
    # an error (disk full, credentials...) are never started again.
    _MAX_ATTEMPTS = 2

    # A running job is taken over only when no runner holds its row lock and
    # its attempt started at least this long ago. The delay covers the instant
    # between the commit that records an attempt and the lock taken after it.
    _ORPHAN_GRACE_SECONDS = 300

    @api.model
    @api.private
    def run_pending_backups(self):
        """Process committed queue entries in bounded cron batches.

        Each attempt is committed as 'running' before any heavy work, and the
        runner then holds the job's row lock until it finishes. If the Odoo
        process dies, PostgreSQL releases the lock: the job is still
        'running' but unlocked, so the next run of the queue starts it again,
        or marks it as failed after ``_MAX_ATTEMPTS`` attempts. The row lock
        prevents duplicate execution.
        """
        require_backup_admin(self)
        for _index in range(10):
            self.flush_model()
            self.env.cr.execute("""
                SELECT id, status, now() AT TIME ZONE 'UTC' FROM backup_job
                WHERE status = 'pending'
                   OR (status = 'running'
                       AND start_time < now() AT TIME ZONE 'UTC' - make_interval(secs => %s))
                ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1
            """, [self._ORPHAN_GRACE_SECONDS])
            row = self.env.cr.fetchone()
            if not row:
                break
            job_id, previous_status, now = row
            job = self.browse(job_id)
            stopped_after = None
            if previous_status == 'running':
                stopped_after = (now - job.start_time).total_seconds()
                _logger.warning("Backup job %s: the Odoo process stopped during attempt %s",
                                job.id, job.attempt_count)
                job._log(f"Attempt {job.attempt_count} did not finish: the Odoo process stopped "
                         f"during the backup.")
            # A stopped attempt may have finished its upload: if so, record that
            # file instead of making and uploading another backup.
            recovered = None
            if previous_status == 'running':
                try:
                    with self.env.cr.savepoint():
                        recovered = job._recover_stopped_upload()
                except Exception as error:
                    _logger.exception('Backup job %s: looking for the stopped upload failed', job.id)
                    job._log(f"Could not look for the file the stopped attempt was uploading: {error}")
            if recovered:
                result = recovered
                self._cleanup_stale_temp_files()  # free what the stopped attempt left behind
            elif previous_status == 'running' and job.attempt_count >= self._MAX_ATTEMPTS:
                message = job._stopped_process_message(stopped_after)
                job.write({'status': 'error', 'error_message': message, 'end_time': fields.Datetime.now()})
                self._cleanup_stale_temp_files()  # free what the stopped attempts left behind
                result = {'success': False, 'message': message, 'backup_job': job}
            elif not job.config_id.active or not job.config_id.all_providers:
                result = {'success': False, 'message': 'Configuration or destinations are inactive.', 'backup_job': job}
                job.write({'status': 'error', 'error_message': result['message'], 'end_time': fields.Datetime.now()})
            elif not job._start_attempt(now):
                continue  # another runner took the job over
            else:
                cpu = suspended_cpu_limit()
                try:
                    with self.env.cr.savepoint(), cpu:
                        result = job.with_context(backup_queue_attempt=True)._process_backup()
                except Exception as error:
                    _logger.exception('Backup job %s failed', job.id)
                    job.write({'status': 'error', 'error_message': str(error), 'end_time': fields.Datetime.now()})
                    result = {'success': False, 'message': str(error), 'backup_job': job}
                if cpu.limit is not None and cpu.used > cpu.limit:
                    job._log(f"The backup used {cpu.used:.0f} seconds of CPU time, more than the "
                             f"{cpu.limit} seconds Odoo allows a task (limit_time_cpu). That limit "
                             f"is lifted while a backup runs, so the worker was not stopped.")
            # Save the outcome before the notification and the retention
            # cleanup: if the process stops during those, the uploaded files
            # stay recorded and the backup is not made and uploaded again.
            job._commit_attempt()
            # The outcome is saved: what this attempt recorded before uploading
            # is no longer needed (committed with the progress below).
            self.env['backup.job.upload'].sudo().search([('job_id', '=', job.id)]).unlink()
            job.config_id._finish_backup(job, result)
            remaining = self.search_count([('status', '=', 'pending')])
            if not self._commit_queue_progress(_index + 1, remaining):
                break

    def _commit_queue_progress(self, done, remaining):
        """Record the cron progress and commit the finished job.

        Odoo 18 counterpart of ``ir.cron._commit_progress`` (added in 19.0).
        Odoo 18 has no per-run time budget, so the batch continues while jobs
        remain; Odoo reschedules the cron when progress reports remaining work.
        """
        self.env['ir.cron']._notify_progress(done=done, remaining=remaining)
        self.env.cr.commit()
        return True

    def _commit_attempt(self):
        """Commit the job without reporting progress to the cron: the attempt
        before the backup starts, then its outcome before the notification
        and the retention cleanup. ``_commit_queue_progress`` reports the
        progress when the job is finished."""
        self.env.cr.commit()

    def _start_attempt(self, started):
        """Commit a new attempt of this job, then lock its row again.

        ``started`` is the database clock, which the takeover delay of
        ``run_pending_backups`` is measured against. Returns False when the
        job could not be locked again because another runner took it over.
        """
        self.ensure_one()
        attempt = self.attempt_count + 1
        self.write({'status': 'running', 'attempt_count': attempt, 'start_time': started, 'end_time': False})
        self._log(f"Attempt {attempt} of {self._MAX_ATTEMPTS} started")
        self._commit_attempt()
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute("""
                    SELECT id FROM backup_job
                    WHERE id = %s AND status = 'running' AND attempt_count = %s
                    FOR UPDATE NOWAIT
                """, [self.id, attempt])
                return bool(self.env.cr.fetchone())
        except psycopg2.errors.LockNotAvailable:
            return False

    def _stopped_process_message(self, stopped_after=None):
        """Explain a backup whose process stopped on every attempt.

        ``stopped_after`` is how long after its start the last attempt was
        found stopped, in seconds. Well short of Odoo's time limit, it rules
        that limit out, and the message must not send the administrator to
        raise a setting that had no part in the failure.
        """
        limit, setting = cron_time_limit()
        elsewhere = ("a memory limit (limit_memory_soft, limit_memory_hard), a process killed by "
                     "the system or a server restart")
        if limit and stopped_after is not None and stopped_after < limit * 0.75:
            cause = (f"The last attempt was found stopped {stopped_after / 60:.0f} minutes after it "
                     f"started, well short of the {limit} seconds Odoo allows a scheduled action "
                     f"({setting}), so that time limit is not the cause. Look in the server log, "
                     f"at the time of each attempt, for {elsewhere}.")
        elif limit:
            cause = (f"Odoo stops scheduled actions that run longer than {limit} seconds ({setting}): "
                     f"set limit_time_real_cron in odoo.conf well above the time a backup takes. "
                     f"A memory limit (limit_memory_soft, limit_memory_hard) or a server restart "
                     f"has the same effect.")
        else:
            cause = ("No time limit applies to scheduled actions, so look in the server log for a "
                     "memory limit (limit_memory_soft, limit_memory_hard) or a restart at the time "
                     "of each attempt.")
        return (f"The Odoo process stopped in the middle of this backup on each of its "
                f"{self.attempt_count} attempts, so it was not started again. {cause}")
