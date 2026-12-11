# -*- coding: utf-8 -*-
# Copyright 2026 René Hechavarría
"""
Tests for backups whose Odoo process stopped during the upload.

Right before uploading, an attempt commits what it is about to send (name,
size, checksums) through a cursor of its own. When the process stops, the next
run of the queue looks for that file at each destination: a complete copy is
recorded as the backup instead of making and uploading another one, which used
to leave a duplicate that retention never saw. What the stopped upload left
unfinished (staging copies, partial SFTP files) is removed.
"""
import contextlib
import json
import os
import tempfile
import time
import zipfile
from unittest.mock import MagicMock, patch

from odoo import Command

from odoo.addons.database_ultimate_backup_lite.tests.test_job_attempts import JobQueueCase
from odoo.tests.common import TransactionCase, tagged

SIZE = 1000
NAME = 'prod_2026_12_11_10_00_00_000000_0123456789ab.zip'


def _record(env, job_id, filename=NAME, size=SIZE, attempt=1):
    """What an attempt commits right before its upload."""
    return env['backup.job.upload'].create({
        'job_id': job_id, 'attempt': attempt, 'filename': filename,
        'info': json.dumps({'size_bytes': size, 'job': {
            'backup_filename': filename, 'backup_format': 'zip', 'include_filestore': True,
            'backup_size_mb': size / (1024 * 1024), 'backup_sha256': 'ab' * 32,
            'verification_status': 'verified', 'verification_details': 'Archive checks passed',
            'work_directory': '/tmp',
        }}),
    })


class RecoveryCase(JobQueueCase):

    def setUp(self):
        super().setUp()
        self.provider = self.config.local_provider_ids
        self.storage = self.provider.backup_directory
        self.config.verify_backups = False
        self.Upload = self.env['backup.job.upload']

    def _record(self, job, **kwargs):
        return _record(self.env, job.id, **kwargs)

    @contextlib.contextmanager
    def _same_cursor(self, *_args):
        """The test's cursor, whose commit does nothing: what is written stays in the test."""
        with patch.object(self.env.cr, 'commit'):
            yield self.env.cr

    def _write(self, directory, name, size):
        path = os.path.join(directory, name)
        with open(path, 'wb') as handle:
            handle.write(b'x' * size)
        return path


@tagged('post_install', '-at_install')
class TestUploadRecord(RecoveryCase):

    def test_upload_is_committed_before_it_starts_and_dropped_after(self):
        job = self._job()
        seen = {}

        def create(job_self, temp_dir):
            return self._write(temp_dir, job_self.backup_filename, SIZE)

        def upload(job_self, path):
            record = self.Upload.search([('job_id', '=', job_self.id)])
            seen.update(count=len(record), filename=record.filename, attempt=record.attempt,
                        info=json.loads(record.info))
            return {f'{self.provider._name}:{self.provider.id}': {'success': True, 'metadata': {}}}

        Job = type(self.Job)
        with patch.object(Job, '_upload_record_cursor', self._same_cursor), \
                patch.object(Job, '_create_backup_file', create), \
                patch.object(Job, '_upload_to_providers', upload):
            self.Job.run_pending_backups()
        self.assertEqual(job.status, 'success')
        self.assertEqual(seen['count'], 1)
        self.assertEqual(seen['filename'], job.backup_filename)
        self.assertEqual(seen['attempt'], 1)
        self.assertEqual(seen['info']['size_bytes'], SIZE)
        self.assertEqual(seen['info']['job']['backup_sha256'], job.backup_sha256)
        self.assertFalse(self.Upload.search([('job_id', '=', job.id)]))

    def test_backup_outside_the_queue_records_nothing(self):
        job = self._job()
        with patch.object(type(self.Job), '_upload_record_cursor') as cursor:
            job._record_upload_start(self._write(self.storage, 'any.zip', SIZE))
        cursor.assert_not_called()

    def test_failure_to_record_does_not_stop_the_backup(self):
        job = self._job().with_context(backup_queue_attempt=True)
        with patch.object(type(self.Job), '_upload_record_cursor', side_effect=OSError('no connection')):
            job._record_upload_start(self._write(self.storage, 'any.zip', SIZE))
        self.assertIn('Could not record the upload before it started (no connection)', job.log_entries)


@tagged('post_install', '-at_install')
class TestStoppedUploadRecovery(RecoveryCase):

    def test_complete_file_is_recorded_instead_of_a_new_backup(self):
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self._record(job)
        self._write(self.storage, NAME, SIZE)
        backup = MagicMock()
        self._run_queue(backup)
        backup.assert_not_called()
        self.assertEqual(job.status, 'success')
        self.assertEqual(job.attempt_count, 1)
        self.assertEqual(job.backup_filename, NAME)
        self.assertEqual(job.backup_sha256, 'ab' * 32)
        self.assertEqual(job.verification_status, 'verified')
        result = json.loads(job.provider_results)[f'{self.provider._name}:{self.provider.id}']
        self.assertTrue(result['success'])
        self.assertTrue(result['recovered'])
        self.assertIn('no new backup was made', job.log_entries)
        self.notify.assert_called_once_with(job, 'success')
        self.sweep.assert_called_once()
        self.assertFalse(self.Upload.search([('job_id', '=', job.id)]))
        # Retention now sees the file: it belongs to a successful job.
        owned = self.config._get_owned_backups(self.provider)
        self.assertEqual([backup['filename'] for backup in owned], [NAME])

    def test_last_attempt_with_complete_file_succeeds(self):
        job = self._job(status='running', attempts=2, started_minutes_ago=60)
        self._record(job, attempt=2)
        self._write(self.storage, NAME, SIZE)
        self._run_queue(MagicMock())
        self.assertEqual(job.status, 'success')
        self.assertFalse(job.error_message)

    def test_file_on_some_destinations_gives_a_warning_without_new_backup(self):
        other_storage = tempfile.TemporaryDirectory(prefix='dub_recovery_other_')
        self.addCleanup(other_storage.cleanup)
        other = self.env['backup.provider.local'].create({
            'name': 'Second Storage', 'backup_directory': other_storage.name, 'check_disk_space': False,
        })
        self.config.local_provider_ids = [Command.link(other.id)]
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self._record(job)
        self._write(self.storage, NAME, SIZE)
        backup = MagicMock()
        self._run_queue(backup)
        backup.assert_not_called()
        self.assertEqual(job.status, 'warning')
        self.assertIn('Only 1/2 provider uploads succeeded', job.error_message)
        results = json.loads(job.provider_results)
        self.assertFalse(results[f'{other._name}:{other.id}']['success'])
        self.notify.assert_called_once_with(job, 'warning')

    def test_truncated_copy_and_staging_files_are_removed_then_backup_made_again(self):
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self._record(job)
        truncated = self._write(self.storage, NAME, SIZE // 2)
        staging = self._write(self.storage, f'.{NAME}.k3j4h5.part', 300)
        unrelated = self._write(self.storage, '.other_backup.zip.a1b2c3.part', 300)
        self._run_queue()
        self.assertIn(('backup', 'running', 2), self.events)
        self.assertEqual(job.status, 'success')
        self.assertFalse(os.path.exists(truncated))
        self.assertFalse(os.path.exists(staging))
        self.assertTrue(os.path.exists(unrelated))  # another upload, maybe still running
        self.assertIn('deleted a truncated copy', job.log_entries)
        self.assertFalse(self.Upload.search([('job_id', '=', job.id)]))

    def test_without_record_the_backup_is_made_again_as_before(self):
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self._write(self.storage, NAME, SIZE)
        self._run_queue()
        self.assertIn(('backup', 'running', 2), self.events)

    def test_destination_that_cannot_be_listed_is_not_counted(self):
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self._record(job)
        with patch.object(type(self.provider), 'list_backups', side_effect=OSError('unmounted')):
            self._run_queue()
        self.assertIn('Could not look for it on Attempts Storage: unmounted', job.log_entries)
        self.assertIn(('backup', 'running', 2), self.events)

    def test_unreadable_record_is_ignored(self):
        job = self._job(status='running', attempts=1, started_minutes_ago=60)
        self.Upload.create({'job_id': job.id, 'attempt': 1, 'filename': NAME, 'info': 'not json'})
        self._run_queue()
        self.assertIn('Ignoring an unreadable record', job.log_entries)
        self.assertIn(('backup', 'running', 2), self.events)

    def test_finished_records_are_vacuumed(self):
        finished = self._job(status='success')
        running = self._job(status='running')
        old = self._record(finished)
        kept = self._record(running)
        deleted = _record(self.env, 999999)
        self.env.flush_all()
        self.env.cr.execute("UPDATE backup_job_upload SET create_date = now() - interval '2 days'")
        self.Upload._gc_finished_uploads()
        self.assertFalse(old.exists())
        self.assertFalse(deleted.exists())
        self.assertTrue(kept.exists())


@tagged('post_install', '-at_install')
class TestPartialUploadCleanup(TransactionCase):

    def setUp(self):
        super().setUp()
        storage = tempfile.TemporaryDirectory(prefix='dub_partial_')
        self.addCleanup(storage.cleanup)
        self.storage = storage.name
        self.local = self.env['backup.provider.local'].create({
            'name': 'Partial Storage', 'backup_directory': self.storage, 'check_disk_space': False,
            'create_subdirectories': True, 'directory_pattern': 'yyyy/mm',
        })

    def _file(self, relative, age_hours=0, size=10):
        path = os.path.join(self.storage, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(b'p' * size)
        stamp = time.time() - age_hours * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_local_upload_stages_under_the_backup_name(self):
        source = self._file('source.bin', size=3 * 1024 * 1024 + 5)
        seen = []
        original = os.replace

        def replace(src, dst):
            seen.append(os.path.basename(src))
            return original(src, dst)

        with patch('odoo.addons.database_ultimate_backup_lite.models.backup_provider_local.os.replace', replace):
            result = self.local.upload_backup(source, NAME)
        self.assertTrue(result['success'], result.get('message'))
        self.assertTrue(seen[0].startswith(f'.{NAME}.') and seen[0].endswith('.part'))
        self.assertEqual(os.path.getsize(result['metadata']['file_path']), os.path.getsize(source))
        # Not a backup: never listed, so never counted or restored.
        self.assertFalse(self.local._is_backup_file(seen[0]))

    def test_local_compare_detects_any_difference(self):
        first = self._file('a.bin', size=2 * 1024 * 1024 + 3)
        same = self._file('b.bin', size=2 * 1024 * 1024 + 3)
        self.assertTrue(self.local._verify_backup_integrity(first, same))
        with open(same, 'r+b') as handle:
            handle.seek(2 * 1024 * 1024 + 1)
            handle.write(b'q')
        self.assertFalse(self.local._verify_backup_integrity(first, same))
        self.assertFalse(self.local._verify_backup_integrity(first, self._file('c.bin', size=4)))

    def test_local_discard_removes_only_this_backups_staging_copies(self):
        mine = self._file(f'2026/12/.{NAME}.abc123.part')
        other = self._file('2026/12/.other.zip.abc123.part')
        backup = self._file(f'2026/12/{NAME}')
        self.assertEqual(self.local.discard_partial_upload(NAME), 1)
        self.assertFalse(os.path.exists(mine))
        self.assertTrue(os.path.exists(other))
        self.assertTrue(os.path.exists(backup))

    def test_local_sweep_removes_day_old_staging_copies_of_any_version(self):
        legacy = self._file('2026/11/.upload-k2j3h4g5', age_hours=30)
        stale = self._file('.old.zip.x1y2z3.part', age_hours=30)
        fresh = self._file('.running.zip.x1y2z3.part', age_hours=1)
        hidden_backup = self._file('.keep.zip', age_hours=30)
        backup = self._file('2026/11/prod.zip', age_hours=30)
        self.assertEqual(self.local.sweep_stale_partial_uploads(), 2)
        self.assertFalse(os.path.exists(legacy))
        self.assertFalse(os.path.exists(stale))
        for path in (fresh, hidden_backup, backup):
            self.assertTrue(os.path.exists(path))

    def test_retention_cleanup_sweeps_stale_staging_copies(self):
        legacy = self._file('.upload-k2j3h4g5', age_hours=30)
        config = self.env['backup.config'].create({
            'name': 'Sweep', 'local_provider_ids': [Command.set(self.local.ids)],
        })
        config.with_context(manual_execution=False).cleanup_old_backups()
        self.assertFalse(os.path.exists(legacy))


class _FakeSFTP:
    """Records the calls a provider makes; files live in a dict."""

    def __init__(self, fail_put=False):
        self.files = {}
        self.calls = []
        self.fail_put = fail_put

    async def makedirs(self, path, exist_ok=False):
        self.calls.append(('makedirs', path))

    async def put(self, local, remote, preserve=False):
        self.calls.append(('put', remote))
        self.files[remote] = os.path.getsize(local) // (2 if self.fail_put else 1)
        if self.fail_put:
            raise OSError('connection lost')

    async def stat(self, path):
        attrs = MagicMock()
        attrs.size = self.files[path]
        attrs.permissions = 0o600
        return attrs

    async def rename(self, old, new):
        self.calls.append(('rename', old, new))
        self.files[new] = self.files.pop(old)

    async def remove(self, path):
        self.calls.append(('remove', path))
        if path not in self.files:
            from asyncssh import SFTPNoSuchFile
            raise SFTPNoSuchFile('no such file')
        del self.files[path]


@tagged('post_install', '-at_install')
class TestSftpPartialUpload(TransactionCase):

    def setUp(self):
        super().setUp()
        try:
            import asyncssh  # noqa: F401
        except ImportError:
            self.skipTest('asyncssh not installed')
        self.sftp_provider = self.env['backup.provider.sftp'].create({
            'name': 'SFTP', 'hostname': 'backup.example.com', 'username': 'odoo',
            'password': 'secret', 'remote_directory': '/backups',
        })
        source = tempfile.NamedTemporaryFile(delete=False)
        source.write(b's' * 2048)
        source.close()
        self.addCleanup(os.unlink, source.name)
        self.source = source.name

    def _connect(self, sftp):
        @contextlib.asynccontextmanager
        async def client():
            yield sftp

        @contextlib.asynccontextmanager
        async def connect(*args, **kwargs):
            conn = MagicMock()
            conn.start_sftp_client = client
            yield conn

        Provider = type(self.sftp_provider)
        stack = contextlib.ExitStack()
        stack.enter_context(patch('asyncssh.connect', connect))
        stack.enter_context(patch.object(Provider, '_get_connection_options', return_value={}))
        stack.enter_context(patch.object(Provider, '_pin_server_host_key'))
        self.addCleanup(stack.close)

    def test_upload_goes_to_a_partial_name_then_is_renamed(self):
        sftp = _FakeSFTP()
        self._connect(sftp)
        result = self.sftp_provider.upload_backup(self.source, NAME)
        self.assertTrue(result['success'], result.get('message'))
        self.assertIn(('put', f'/backups/.{NAME}.part'), sftp.calls)
        self.assertIn(('rename', f'/backups/.{NAME}.part', f'/backups/{NAME}'), sftp.calls)
        self.assertEqual(sftp.files, {f'/backups/{NAME}': 2048})
        self.assertEqual(result['metadata']['remote_path'], f'/backups/{NAME}')

    def test_failed_upload_leaves_no_file(self):
        sftp = _FakeSFTP(fail_put=True)
        self._connect(sftp)
        result = self.sftp_provider.upload_backup(self.source, NAME)
        self.assertFalse(result['success'])
        self.assertEqual(sftp.files, {})

    def test_discard_removes_the_partial_file(self):
        sftp = _FakeSFTP()
        sftp.files[f'/backups/.{NAME}.part'] = 10
        self._connect(sftp)
        self.assertEqual(self.sftp_provider.discard_partial_upload(NAME), 1)
        self.assertEqual(self.sftp_provider.discard_partial_upload(NAME), 0)


@tagged('post_install', '-at_install')
class TestZipCopyBuffer(TransactionCase):

    def test_zip_entries_match_zipfile_write(self):
        Job = type(self.env['backup.job'])
        with tempfile.TemporaryDirectory() as work:
            big = os.path.join(work, 'big.bin')
            with open(big, 'wb') as handle:
                handle.write(os.urandom(3 * 1024 * 1024 + 17))
            os.utime(big, (1_700_000_000, 1_700_000_000))
            ours, reference = os.path.join(work, 'ours.zip'), os.path.join(work, 'reference.zip')
            with zipfile.ZipFile(ours, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
                Job._zip_add_file(zf, big, 'filestore/ab/big')
                Job._zip_add_file(zf, big, 'dump.sql', compress_type=zipfile.ZIP_DEFLATED)
            with zipfile.ZipFile(reference, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
                zf.write(big, 'filestore/ab/big')
                zf.write(big, 'dump.sql', compress_type=zipfile.ZIP_DEFLATED)
            with zipfile.ZipFile(ours) as mine, zipfile.ZipFile(reference) as theirs:
                self.assertIsNone(mine.testzip())
                for name in ('filestore/ab/big', 'dump.sql'):
                    a, b = mine.getinfo(name), theirs.getinfo(name)
                    self.assertEqual((a.CRC, a.file_size, a.compress_type, a.date_time, a.external_attr),
                                     (b.CRC, b.file_size, b.compress_type, b.date_time, b.external_attr))
            with open(ours, 'rb') as mine, open(reference, 'rb') as theirs:
                self.assertEqual(mine.read(), theirs.read())
