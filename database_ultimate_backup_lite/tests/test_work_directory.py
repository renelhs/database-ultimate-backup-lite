# -*- coding: utf-8 -*-
# Copyright 2026 René Hechavarría
"""
Tests for the working directory of backups (where temporary files go).

Since Ubuntu 24.10 and Debian 13, /tmp is a tmpfs: in RAM, and limited to half
of it. A backup must not fill it: it uses a directory on disk instead, fails
before writing anything when no directory has room, and names the directory
in its errors.
"""
import errno
import json
import os
import shutil
import tempfile
from typing import NamedTuple
from unittest.mock import mock_open, patch

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.database_ultimate_backup_lite.models import (
    backup_job as backup_job_module,
)
from odoo.addons.database_ultimate_backup_lite.models import backup_utils

GB = 1024 ** 3


class Usage(NamedTuple):
    total: int
    used: int
    free: int


@tagged('post_install', '-at_install')
class TestWorkDirectory(TransactionCase):

    def setUp(self):
        super().setUp()
        sandbox = tempfile.TemporaryDirectory(prefix='dub_workdir_')
        self.addCleanup(sandbox.cleanup)
        self.root = os.path.realpath(sandbox.name)
        self.system = os.path.join(self.root, 'tmp')
        self.data = os.path.join(self.root, 'data', 'backup_tmp')  # created on demand
        self.var_tmp = os.path.join(self.root, 'var_tmp')
        os.makedirs(self.system)
        os.makedirs(self.var_tmp)
        storage = os.path.join(self.root, 'storage')
        os.makedirs(storage)
        provider = self.env['backup.provider.local'].create({
            'name': 'Work Dir Storage', 'backup_directory': storage, 'check_disk_space': False,
        })
        self.config = self.env['backup.config'].create({
            'name': 'Work Dir Backup', 'local_provider_ids': [Command.set(provider.ids)],
        })
        self.job = self.env['backup.job'].create({
            'config_id': self.config.id, 'database_name': self.env.cr.dbname,
            'backup_format': 'zip', 'status': 'pending',
        })
        # Simulated filesystems: {path: (type, free bytes)}; anything else is a roomy disk.
        self.disks = {}
        self._patch(type(self.job), '_automatic_work_roots',
                    return_value=[self.system, self.data, self.var_tmp])
        self._patch(backup_job_module, 'filesystem_type', side_effect=self._fstype)
        self._patch(backup_job_module.shutil, 'disk_usage', side_effect=self._usage)
        for name in ('TMPDIR', 'TEMP', 'TMP'):
            self._patch_env(name)

    def _patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _patch_env(self, name, value=None):
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    def _disk(self, path):
        """The simulated filesystem of the deepest root that contains *path*."""
        path = os.path.realpath(path)
        roots = [root for root in self.disks if os.path.commonpath((root, path)) == root]
        return self.disks[max(roots, key=len)] if roots else ('ext4', 500 * GB)

    def _fstype(self, path):
        return self._disk(path)[0]

    def _usage(self, path):
        free = self._disk(path)[1]
        return Usage(free * 2, free, free)

    _choose_args = ()

    def _need(self, minimum, expected):
        return self._patch(type(self.job), '_estimate_work_space', return_value=(minimum, expected))

    # -- Choice -----------------------------------------------------------------

    def test_system_temp_dir_on_disk_is_kept_and_nothing_else_is_created(self):
        self._need(1 * GB, 3 * GB)
        plan = self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.system)
        self.assertEqual(len(plan['probes']), 1)
        self.assertFalse(os.path.exists(self.data), 'unused candidates must not be created')

    def test_tmpfs_system_temp_dir_is_replaced_by_the_data_directory(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self._need(1 * GB, 3 * GB)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.data)
        self.assertTrue(os.path.isdir(self.data))
        self.assertEqual(os.stat(self.data).st_mode & 0o777, 0o700)
        self.assertIn(f"{self.system} was not used: it is stored in memory (tmpfs)", self.job.log_entries)

    def test_small_system_temp_dir_is_replaced_by_a_roomier_disk(self):
        self.disks[self.system] = ('ext4', 2 * GB)
        self.disks[os.path.dirname(self.data)] = ('ext4', 1 * GB)
        self._need(1 * GB, 3 * GB)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.var_tmp)
        self.assertIn('it has only 2.00 Gb free', self.job.log_entries)

    def test_tmpfs_is_used_when_only_it_has_room_with_a_warning(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self.disks[os.path.dirname(self.data)] = ('ext4', 2 * GB)
        self.disks[self.var_tmp] = ('ext4', 2 * GB)
        self._need(1 * GB, 3 * GB)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.system)
        self.assertIn('Warning: %s is stored in memory' % self.system, self.job.log_entries)

    def test_disk_with_room_for_the_minimum_beats_a_larger_tmpfs(self):
        self.disks[self.system] = ('tmpfs', 2.5 * GB)
        self.disks[os.path.dirname(self.data)] = ('ext4', 1.5 * GB)
        self.disks[self.var_tmp] = ('ext4', 0.5 * GB)
        self._need(1 * GB, 3 * GB)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.data)
        self.assertIn('may not have enough free space', self.job.log_entries)

    def test_configured_directory_is_used_even_on_tmpfs(self):
        configured = os.path.join(self.root, 'configured')
        self.disks[configured] = ('tmpfs', 50 * GB)
        self.config.work_directory = configured
        self._need(1 * GB, 3 * GB)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, configured)
        self.assertIn('set in the configuration', self.job.log_entries)

    def test_tmpdir_is_used_as_given(self):
        self._patch_env('TMPDIR', self.var_tmp)
        self.disks[self.var_tmp] = ('ext4', 2 * GB)
        self._need(1 * GB, 3 * GB)
        with patch.object(tempfile, 'gettempdir', return_value=self.var_tmp):
            self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.var_tmp)
        self.assertIn('set by the TMPDIR environment variable', self.job.log_entries)

    def test_tmpdir_in_memory_is_not_taken_as_a_choice(self):
        """pam_tmpdir sets TMPDIR to /tmp/user/<uid>, inside the tmpfs."""
        self._patch_env('TMPDIR', self.system)
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self._need(1 * GB, 3 * GB)
        with patch.object(tempfile, 'gettempdir', return_value=self.system):
            self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.data)

    def test_unknown_database_size_still_prefers_a_disk(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self._need(0, None)
        self.job._choose_work_directory()
        self.assertEqual(self.job.work_directory, self.data)
        self.assertIn('the database size could not be read', self.job.log_entries)

    # -- Failing early ----------------------------------------------------------

    def test_backup_fails_before_writing_when_no_directory_has_room(self):
        self.disks[self.root] = ('ext4', 1 * GB)
        self._need(4 * GB, 6 * GB)
        with patch.object(type(self.job), '_create_backup_file') as create, \
                patch.object(type(self.job), '_cleanup_stale_temp_files'):
            result = self.job._process_backup()
        create.assert_not_called()
        self.assertFalse(result['success'])
        self.assertEqual(self.job.status, 'error')
        self.assertTrue(self.job.error_message.startswith(self.job._NO_ROOM_PREFIX))
        self.assertIn('at least 4.00 Gb', self.job.error_message)
        self.assertIn(self.system, self.job.error_message)
        self.assertFalse([name for name in os.listdir(self.system) if name.startswith('odoo_backup_')])

    def test_unusable_configured_directory_is_reported(self):
        blocker = os.path.join(self.root, 'a-file')
        open(blocker, 'w', encoding='utf-8').close()
        self.config.work_directory = os.path.join(blocker, 'sub')
        self._need(0, 1 * GB)
        plan = self.job._work_directory_plan()
        self.assertIsNone(plan['chosen'])
        self.assertIn('cannot be used', self.job._no_room_message(plan))

    def test_backup_writes_its_temporary_files_in_the_chosen_directory(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self._need(0, 1 * GB)
        seen = {}

        def create(job, temp_dir):
            seen['temp_dir'] = temp_dir
            raise OSError(errno.ENOSPC, 'No space left on device')

        with patch.object(type(self.job), '_create_backup_file', create), \
                patch.object(type(self.job), '_cleanup_stale_temp_files'):
            self.job._process_backup()
        self.assertEqual(os.path.dirname(seen['temp_dir']), self.data)
        self.assertFalse(os.path.exists(seen['temp_dir']), 'the temp dir is removed afterwards')
        self.assertIn(f'No space left on device while writing temporary files in {self.data}',
                      self.job.error_message)

    def test_full_tmpfs_error_suggests_a_directory_on_disk(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self.job.work_directory = self.system
        message = self.job._format_backup_error(OSError(errno.ENOSPC, 'No space left on device'))
        self.assertIn('is stored in memory (tmpfs)', message)
        self.assertIn('TMPDIR', message)

    # -- Estimate ---------------------------------------------------------------

    def test_estimate_counts_the_dump_the_archive_and_the_filestore(self):
        filestore = os.path.join(self.root, 'filestore')
        os.makedirs(os.path.join(filestore, 'ab'))
        with open(os.path.join(filestore, 'ab', 'file'), 'wb') as fh:
            fh.write(b'x' * 1000)
        self._patch(type(self.job), '_database_table_bytes', return_value=4000)
        with patch.object(type(backup_job_module.tools.config), 'filestore', return_value=filestore):
            self.assertEqual(self.job._estimate_work_space(), (1000, 6000))
            self.job.backup_format = 'dump'
            self.assertEqual(self.job._estimate_work_space(), (0, 1000))

    def test_database_size_is_read(self):
        size = self.job._database_table_bytes()
        self.assertGreater(size, 0)

    # -- Sweep, configuration -----------------------------------------------------

    def test_sweep_covers_configured_and_recorded_directories(self):
        configured = os.path.join(self.root, 'configured')
        recorded = os.path.join(self.root, 'recorded')
        self.config.work_directory = configured
        self.job.work_directory = recorded
        dead = {'pid': os.getpid(), 'token': 'before-reload', 'origin': backup_utils.process_origin()}
        leftovers = []
        for root in (configured, recorded, self.var_tmp):
            os.makedirs(root, exist_ok=True)
            path = tempfile.mkdtemp(prefix='odoo_backup_', dir=root)
            with open(os.path.join(path, self.job._TEMP_OWNER_MARKER), 'w', encoding='utf-8') as fh:
                json.dump(dead, fh)
            leftovers.append(path)
        unrelated = tempfile.mkdtemp(prefix='other_', dir=configured)
        self.env['backup.job']._cleanup_stale_temp_files()
        for path in leftovers:
            self.assertFalse(os.path.exists(path), path)
        self.assertTrue(os.path.isdir(unrelated))

    def test_relative_working_directory_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.config.work_directory = 'relative/path'
            self.config.flush_recordset()

    def _check(self):
        action = self.config.action_check_work_directory()
        self.assertEqual((action['res_model'], action['target']), ('backup.work.directory.check', 'new'))
        return self.env['backup.work.directory.check'].browse(action['res_id'])

    def test_check_button_opens_a_dialog_with_the_choice(self):
        self.disks[self.system] = ('tmpfs', 8 * GB)
        self._need(1 * GB, 3 * GB)
        check = self._check()
        self.assertEqual(check.state, 'ready')
        self.assertEqual(check.work_directory, self.data)
        self.assertEqual(check.chosen_by, 'Chosen automatically')
        self.assertEqual(check.filesystem, 'ext4')
        self.assertEqual(check.free_space, '500.00 Gb')
        self.assertEqual(check.space_needed, 'about 3.00 Gb, at least 1.00 Gb')
        self.assertIn(f'The system temporary directory {self.system} was not used', check.details)

        self.disks = {self.root: ('ext4', 0), self.system: ('tmpfs', 8 * GB)}
        check = self._check()
        self.assertEqual(check.state, 'warning')
        self.assertEqual((check.work_directory, check.filesystem), (self.system, 'tmpfs, in memory'))
        self.assertIn(f'Warning: {self.system} is stored in memory', check.details)

        self.disks = {self.root: ('ext4', 0)}
        check = self._check()
        self.assertEqual(check.state, 'no_room')
        self.assertFalse(check.work_directory)
        self.assertIn(f'- {self.system} (ext4, 0 bytes free)', check.details)

    def test_check_dialog_on_a_system_without_filesystem_types(self):
        """Outside Linux the filesystem type is unknown: it is not shown as a type."""
        self._need(0, 1 * GB)
        with patch.object(backup_job_module, 'filesystem_type', return_value=None):
            check = self._check()
            self.assertEqual(check.filesystem, 'Not detected (only detected on Linux)')
            self.assertFalse(check.details)
            self.job._choose_work_directory(*self._choose_args)
        self.assertIn(f'Working directory: {self.system} (500.00 Gb free), the system temporary directory.',
                      self.job.log_entries)

    def test_check_dialog_reports_an_unusable_configured_directory(self):
        blocker = os.path.join(self.root, 'a-file')
        open(blocker, 'w', encoding='utf-8').close()
        self.config.work_directory = os.path.join(blocker, 'sub')
        self._need(0, 1 * GB)
        check = self._check()
        self.assertEqual(check.state, 'no_room')
        self.assertIn('cannot be used', check.headline)

    def test_notice_when_system_temp_dir_is_in_memory(self):
        with patch.object(backup_job_module.tempfile, 'gettempdir', return_value=self.system), \
                patch('odoo.addons.database_ultimate_backup_lite.models.backup_config.filesystem_type',
                      return_value='tmpfs'):
            self.config.invalidate_recordset(['work_directory_notice'])
            self.assertIn('stored in memory (tmpfs)', self.config.work_directory_notice)
            self.config.work_directory = self.var_tmp
            self.config.invalidate_recordset(['work_directory_notice'])
            self.assertFalse(self.config.work_directory_notice)


@tagged('post_install', '-at_install')
class TestFilesystemType(TransactionCase):

    MOUNTS = (
        "/dev/sda1 / ext4 rw,relatime 0 0\n"
        "tmpfs /tmp tmpfs rw,nosuid,nodev,size=4G,usrquota 0 0\n"
        "/dev/sdb1 /mnt/backup\\040disk xfs rw 0 0\n"
    )

    def _type(self, path):
        with patch('builtins.open', mock_open(read_data=self.MOUNTS)), \
                patch.object(backup_utils.os.path, 'realpath', side_effect=lambda p: p):
            return backup_utils.filesystem_type(path)

    def test_longest_mount_point_wins(self):
        self.assertEqual(self._type('/tmp/odoo_backup_x'), 'tmpfs')
        self.assertEqual(self._type('/var/tmp'), 'ext4')
        self.assertEqual(self._type('/tmpfoo'), 'ext4')
        self.assertEqual(self._type('/mnt/backup disk/odoo'), 'xfs')

    def test_unknown_without_proc_mounts(self):
        with patch('builtins.open', side_effect=OSError):
            self.assertIsNone(backup_utils.filesystem_type('/tmp'))

    def test_directory_size_ignores_links(self):
        root = tempfile.mkdtemp(prefix='dub_size_')
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, 'a'))
        with open(os.path.join(root, 'a', 'f'), 'wb') as fh:
            fh.write(b'x' * 10)
        os.symlink(os.path.join(root, 'a', 'f'), os.path.join(root, 'link'))
        os.symlink(os.path.join(root, 'a'), os.path.join(root, 'dirlink'))
        self.assertEqual(backup_utils.directory_size(root), 10)
