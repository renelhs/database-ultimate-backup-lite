# -*- coding: utf-8 -*-
# Copyright 2026 René Hechavarría

from odoo import fields, models


class BackupWorkDirectoryCheck(models.TransientModel):
    """Read-only report of where the next backup would write its temporary files.

    Filled by ``backup.config.action_check_work_directory``; it changes nothing.
    """
    _name = 'backup.work.directory.check'
    _description = 'Backup Working Directory Check'

    config_id = fields.Many2one('backup.config', string='Configuration', required=True,
                                ondelete='cascade', readonly=True)
    state = fields.Selection([
        ('ready', 'Ready'),
        ('warning', 'Warning'),
        ('no_room', 'Not Enough Space'),
    ], string='Result', required=True, readonly=True)
    headline = fields.Char(string='Summary', readonly=True)
    work_directory = fields.Char(string='Working Directory', readonly=True)
    chosen_by = fields.Char(string='Chosen By', readonly=True)
    filesystem = fields.Char(string='Filesystem', readonly=True)
    free_space = fields.Char(string='Free Space', readonly=True)
    space_needed = fields.Char(
        string='Space Needed', readonly=True,
        help='Estimated from the size of the database tables (indexes excluded) and of the '
             'filestore. The backup fails before starting only when the directory has less '
             'than the minimum.')
    details = fields.Text(string='Details', readonly=True)
