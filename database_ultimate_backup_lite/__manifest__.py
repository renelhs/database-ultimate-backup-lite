# -*- coding: utf-8 -*-
{
    'name': "Database Ultimate Backup Lite: Free Auto Backup to Local & SFTP",

    'summary': "Free backup for Odoo: automatic database backup with local backup and SFTP backup, scheduling, retention of old backups, integrity checks and email alerts. Need Amazon S3, Google Drive, Dropbox, OneDrive, Azure, Odoo.sh or encryption? Upgrade to Database Ultimate Backup.",

    'description': """
        Database Ultimate Backup Lite - Free Backup Solution with Local & SFTP
        ======================================================================

        A free, reliable database backup solution for Odoo 18.0 with local and SFTP
        remote storage, automated scheduling, retention policies, and comprehensive monitoring.

        Core Features
        -------------
        * **Local Storage**: Store backups on local filesystem or network-mounted drives
        * **SFTP Remote Storage**: Securely transfer backups to remote servers via SSH/SFTP
        * **Backup Formats**: ZIP archives with or without filestore, or PostgreSQL custom dumps
        * **Integrity Verification**: ZIP CRC checks, full PostgreSQL archive parsing, and recorded SHA-256 checksums
        * **Flexible Scheduling**: Queued manual and scheduled backups via configurable cron jobs
        * **Retention Policies**: Keep last N backups or retain for N days
        * **Automated Cleanup**: Automatic removal of old backups based on policy
        * **Job Monitoring**: Track backup history, status, duration, and file sizes
        * **Email Notifications**: Get notified on backup success or failure
        * **Success Rate Tracking**: Monitor backup reliability over time

        SFTP Provider Features
        ----------------------
        * High-performance transfers powered by AsyncSSH
        * Password-based authentication
        * Automatic remote directory creation
        * Upload verification (size check)
        * Configurable connection and transfer timeouts

        Security Features
        -----------------
        * Two-tier access control: User and Administrator roles. Creating a
          database dump requires the Backup Administrator group (or the backup
          cron user); read-only Backup Users cannot trigger dumps.
        * Administrator-only access to SFTP credentials
        * Neutralized copies (``odoo-bin neutralize``, or a restore or
          duplication with "Neutralize") drop the SFTP password
        * Granular model-level permissions

        Security Note: list_db and database dumps
        -----------------------------------------
        To keep scheduled backups working when web database management is
        disabled, this module performs its dump using an internal routine that
        intentionally does NOT apply Odoo's ``@check_db_management_enabled``
        gate. As a result, a full database dump can still be produced even when
        ``list_db = False`` is set in ``odoo.conf``. Access is instead enforced
        by requiring the Backup Administrator group, so setting
        ``list_db = False`` alone is not sufficient to prevent dumps via this
        module — restrict membership of the backup administrator group
        accordingly.

        Installation
        ------------
        1. Install Python dependencies with the Python that runs Odoo:
           pip install -r database_ultimate_backup_lite/requirements.txt
        2. Install the module from the Apps menu

    """,

    'author': "René Hechavarría",
    'website': "https://github.com/renelhs",
    'maintainer': "René Hechavarría",

    'category': 'Administration',
    'version': '18.0.1.4.0',

    # Module dependencies
    'depends': ['base'],

    # External dependencies. Minimum version only: Odoo checks it on install
    # and on every upgrade (including -u all), so the upper bound stays in
    # requirements.txt. Parsing the version requires the `packaging` library
    # listed there.
    'external_dependencies': {
        'python': ['asyncssh>=2.21.0'],
    },

    # Data files
    'data': [
        # Security
        'security/backup_security.xml',
        'security/ir.model.access.csv',

        # Data
        'data/backup_cron.xml',
        'data/backup_provider_data.xml',

        # Views
        'views/backup_config_views.xml',
        'views/backup_job_views.xml',
        'views/backup_provider_views.xml',
        'wizard/backup_work_directory_check_views.xml',
        'views/menus.xml'
    ],

    'installable': True,
    'auto_install': False,
    'application': True,

    'license': 'Other OSI approved licence',

    # Store metadata
    'price': 0,
    'currency': 'USD',

    # Images
    'images': [
        'static/description/banner.png',
    ],
}
