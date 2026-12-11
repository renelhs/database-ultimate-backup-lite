# -*- coding: utf-8 -*-
# Copyright 2026 René Hechavarría
"""
Tests for the filestore line in the backup log.

A filestore keeps files that no attachment uses (attachments deleted outside
Odoo, migrations, a filestore copied from another database). The ZIP backup
still contains every file; the log only says how many of them no attachment
uses and how many Odoo will remove on its own.
"""
import io
import os
import tempfile
import zipfile
from unittest.mock import patch

from odoo import Command, tools
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.database_ultimate_backup_lite.models import backup_job as backup_job_module
from odoo.addons.database_ultimate_backup_lite.models.backup_utils import FilestoreUsage

USED = 'aa/aa' + '1' * 38
UNUSED = 'bb/bb' + '2' * 38
UNUSED_MARKED = 'cc/cc' + '3' * 38


@tagged('post_install', '-at_install')
class TestFilestoreUsage(TransactionCase):

    def setUp(self):
        super().setUp()
        sandbox = tempfile.TemporaryDirectory(prefix='dub_filestore_')
        self.addCleanup(sandbox.cleanup)
        self.root = os.path.realpath(sandbox.name)
        self.filestore = os.path.join(self.root, 'filestore')
        self.dump_dir = os.path.join(self.root, 'dump')
        os.makedirs(self.dump_dir)
        for name in ('dump.sql', 'manifest.json'):
            with open(os.path.join(self.dump_dir, name), 'w') as fh:
                fh.write('{}')
        self.files = {
            USED: b'u' * 100,
            UNUSED: b'x' * 2000,
            UNUSED_MARKED: b'y' * 300,
            'checklist/' + UNUSED_MARKED: b'',
            'upload/' + UNUSED[3:] + '-0123456789abcdef': b'tmp',  # Odoo 20 upload spool
            'thirdparty/' + UNUSED: b'other module',  # not Odoo's layout
            'aa/not-a-sha': b'odd',
        }
        for name, content in self.files.items():
            path = os.path.join(self.filestore, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as fh:
                fh.write(content)
        provider = self.env['backup.provider.local'].create({
            'name': 'Filestore Usage Storage', 'backup_directory': self.root,
            'check_disk_space': False,
        })
        config = self.env['backup.config'].create({
            'name': 'Filestore Usage', 'local_provider_ids': [Command.set(provider.ids)],
        })
        self.job = self.env['backup.job'].create({
            'config_id': config.id, 'database_name': self.env.cr.dbname,
            'backup_format': 'zip', 'status': 'pending',
        })

    def _write_zip(self, referenced=(USED,), marked=(), **kwargs):
        for name in marked:
            path = os.path.join(self.filestore, 'checklist', name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'wb').close()
            self.files['checklist/' + name] = b''
        stream = io.BytesIO()
        usage = FilestoreUsage(referenced) if referenced is not None else None
        with patch.object(tools.config, 'filestore', return_value=self.filestore), \
                patch.object(type(self.job), '_filestore_usage', return_value=usage):
            self.job._write_backup_zip(stream, self.dump_dir, self.env.cr.dbname, **kwargs)
        stream.seek(0)
        with zipfile.ZipFile(stream) as zf:
            return set(zf.namelist())

    def _expected_names(self):
        return {'dump.sql', 'manifest.json'} | {'filestore/' + name for name in self.files}

    def test_log_counts_unused_files_and_keeps_them_in_the_zip(self):
        names = self._write_zip()
        self.assertEqual(names, self._expected_names(), "the archive must stay unchanged")
        log = self.job.log_entries
        self.assertIn("Filestore: 7 files (", log)
        self.assertIn("2 of them (2.25 Kb) are not used by any attachment", log)
        self.assertIn("1 of them (300.00 bytes) is marked for Odoo's own cleanup; "
                      "Odoo does not remove the rest.", log)
        self.assertIn("They are still in this backup", log)

    def test_log_when_every_attachment_file_is_used(self):
        self._write_zip(referenced=(USED, UNUSED, '/' + UNUSED_MARKED))
        self.assertIn("Every attachment file in it is in use.", self.job.log_entries)
        self.assertNotIn("not used by any attachment", self.job.log_entries)

    def test_log_when_no_unused_file_is_marked(self):
        self._write_zip(referenced=(USED, UNUSED_MARKED))
        self.assertIn("1 of them (1.95 Kb) is not used by any attachment. "
                      "Odoo does not remove it on its own. It is still in this backup", self.job.log_entries)

    def test_log_when_every_unused_file_is_marked(self):
        self._write_zip(referenced=(USED, UNUSED))
        self.assertIn("1 of them (300.00 bytes) is not used by any attachment. "
                      "It is marked for Odoo's own cleanup.", self.job.log_entries)

    def test_log_when_several_unused_files_are_all_marked(self):
        self._write_zip(referenced=(USED,), marked=(UNUSED,))
        self.assertIn("2 of them (2.25 Kb) are not used by any attachment. "
                      "All of them are marked for Odoo's own cleanup. "
                      "They are still in this backup", self.job.log_entries)

    def test_unreadable_attachments_skip_the_line_not_the_backup(self):
        names = self._write_zip(referenced=None)
        self.assertEqual(names, self._expected_names())
        self.assertNotIn("Filestore:", self.job.log_entries or '')

    def test_no_line_without_filestore(self):
        names = self._write_zip(with_filestore=False)
        self.assertEqual(names, {'dump.sql', 'manifest.json'})
        self.assertNotIn("Filestore:", self.job.log_entries or '')

    def test_filestore_usage_reads_committed_attachments(self):
        self.env.cr.execute("SELECT store_fname FROM ir_attachment "
                            "WHERE store_fname IS NOT NULL LIMIT 1")
        row = self.env.cr.fetchone()
        usage = self.job._filestore_usage(self.env.cr.dbname)
        self.assertIsInstance(usage, FilestoreUsage)
        if row:
            self.assertIn(row[0], usage.referenced)

    def test_filestore_usage_failure_returns_none(self):
        with patch.object(backup_job_module.odoo.sql_db, 'db_connect',
                          side_effect=RuntimeError("down")):
            self.assertIsNone(self.job._filestore_usage(self.env.cr.dbname))
