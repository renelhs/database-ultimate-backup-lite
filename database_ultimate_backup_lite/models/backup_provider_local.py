# -*- coding: utf-8 -*-

import os
import shutil
import tempfile
import time
import datetime
import logging

from odoo import models, fields, api
from odoo.exceptions import UserError, ValidationError
from .backup_utils import require_backup_admin, validate_filename, confined_path

_logger = logging.getLogger(__name__)


class BackupProviderLocal(models.Model):
    """
    Local filesystem backup provider.
    
    Stores backups in the local filesystem with support for
    directory organization, cleanup, and verification.
    """
    _name = 'backup.provider.local'
    _description = 'Local Backup Provider'
    _inherit = 'backup.provider.abstract'
    
    provider_type = fields.Selection(
        selection=[('local', 'Local Storage')],
        default='local',
        readonly=True
    )
    
    # Local-specific configuration
    backup_directory = fields.Char(
        string='Backup Directory',
        required=True,
        default='/home/backups',
        help='Full path to the directory where backups will be stored'
    )
    create_subdirectories = fields.Boolean(
        string='Create Subdirectories',
        default=False,
        help='Create subdirectories by date for better organization'
    )
    directory_pattern = fields.Selection([
        ('yyyy-mm-dd', 'YYYY-MM-DD'),
        ('yyyy/mm', 'YYYY/MM'),
        ('yyyy/mm/dd', 'YYYY/MM/DD'),
        ('none', 'No Subdirectories'),
    ], string='Directory Pattern', default='yyyy-mm-dd')
    max_directory_size_gb = fields.Float(
        string='Max Directory Size (GB)',
        default=100.0,
        help='Maximum size allowed for the backup directory (0 = unlimited)'
    )
    check_disk_space = fields.Boolean(
        string='Check Disk Space',
        default=True,
        help='Check available disk space before creating backups'
    )
    min_free_space_gb = fields.Float(
        string='Minimum Free Space (GB)',
        default=5.0,
        help='Minimum free disk space required to create backups'
    )
    
    # Override abstract methods
    def test_connection(self):
        """Test local directory access and permissions."""
        require_backup_admin(self)
        self.ensure_one()
        
        try:
            # Check if directory exists
            if not os.path.exists(self.backup_directory):
                # Try to create it
                os.makedirs(self.backup_directory, mode=0o755, exist_ok=True)
                message = "Directory created successfully: %s" % self.backup_directory
            else:
                message = "Directory exists and is accessible: %s" % self.backup_directory
            
            # Check write permissions
            try:
                with tempfile.TemporaryFile(dir=self.backup_directory, mode='w+') as stream:
                    stream.write('test')
                    stream.flush()
                message += "\n" + "Write permissions: OK"
            except (IOError, OSError) as e:
                raise UserError("No write permission in directory: %s" % str(e))
            
            # Check disk space
            if self.check_disk_space:
                free_space = self._get_free_disk_space()
                message += "\n" + "Available disk space: %.2f GB" % free_space
                
                if free_space < self.min_free_space_gb:
                    raise UserError(
                        "Insufficient disk space. Available: %.2f GB, Required: %.2f GB" 
                        % (free_space, self.min_free_space_gb)
                    )
            
            return {
                'success': True,
                'message': message
            }
        except Exception as e:
            error_msg = "Connection test failed: %s" % str(e)
            
            return {
                'success': False,
                'message': error_msg
            }
    
    def upload_backup(self, backup_file_path, remote_filename):
        """Copy backup file to local directory."""
        require_backup_admin(self)
        validate_filename(remote_filename)
        self.ensure_one()
        
        try:
            # Determine target directory
            target_dir = confined_path(self.backup_directory, self._get_target_directory(), allow_root=True)
            
            # Ensure target directory exists
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
            
            # Check available space
            if self.check_disk_space:
                backup_size = os.path.getsize(backup_file_path) / (1024**3)  # Convert to GB
                free_space = self._get_free_disk_space()
                
                if free_space - backup_size < self.min_free_space_gb:
                    raise UserError(
                        "Insufficient disk space for backup. Required: %.2f GB, Available: %.2f GB" 
                        % (backup_size + self.min_free_space_gb, free_space)
                    )
            
            # Copy file to target directory
            target_path = confined_path(self.backup_directory, os.path.join(target_dir, remote_filename))
            
            if self.max_directory_size_gb:
                used = self._get_directory_size(self.backup_directory)
                if used + os.path.getsize(backup_file_path) > self.max_directory_size_gb * 1024**3:
                    raise UserError("Maximum backup directory size would be exceeded.")
            # The staging name carries the backup's name, so the copy a stopped
            # process leaves behind can be found and removed (discard_partial_upload).
            fd, staging = tempfile.mkstemp(prefix=f'.{remote_filename}.', suffix='.part', dir=target_dir)
            os.close(fd)
            try:
                shutil.copyfile(backup_file_path, staging)
                if not self._verify_backup_integrity(staging, backup_file_path):
                    raise UserError("Backup verification failed after upload")
                os.replace(staging, target_path)
            finally:
                if os.path.exists(staging):
                    os.unlink(staging)
            
            # Get file stats
            file_stats = os.stat(target_path)
            
            return {
                'success': True,
                'message': "Backup uploaded successfully to: %s" % target_path,
                'metadata': {
                    'file_path': target_path,
                    'size_bytes': file_stats.st_size,
                    'size_gb': file_stats.st_size / (1024**3),
                    'created_date': datetime.datetime.fromtimestamp(file_stats.st_ctime, datetime.timezone.utc).replace(tzinfo=None),
                    'modified_date': datetime.datetime.fromtimestamp(file_stats.st_mtime, datetime.timezone.utc).replace(tzinfo=None),
                }
            }
        except Exception as e:
            return {
                'success': False,
                'message': "Upload failed: %s" % str(e),
                'metadata': {}
            }
    
    def download_backup(self, remote_filename, local_path):
        """Copy backup file from local directory to specified path."""
        require_backup_admin(self)
        validate_filename(remote_filename)
        self.ensure_one()
        
        try:
            # Find the backup file
            backup_file_path = self._find_backup_file(remote_filename)
            
            if not backup_file_path or not os.path.exists(backup_file_path):
                raise UserError("Backup file not found: %s" % remote_filename)
            
            # Copy to target location
            shutil.copy2(backup_file_path, local_path)
            
            # Verify the copy
            if not self._verify_backup_integrity(local_path, backup_file_path):
                raise UserError("Backup verification failed after download")
            
            return {
                'success': True,
                'message': "Backup downloaded successfully to: %s" % local_path
            }
        except Exception as e:
            return {
                'success': False,
                'message': "Download failed: %s" % str(e)
            }
    
    def list_backups(self, prefix=None):
        """List backup files in local directory."""
        require_backup_admin(self)
        self.ensure_one()
        
        try:
            backups = []
            
            # Search in all subdirectories if using directory pattern
            search_dirs = [self.backup_directory]
            if self.create_subdirectories and self.directory_pattern != 'none':
                # Add common subdirectories
                for root, dirs, files in os.walk(self.backup_directory):
                    search_dirs.extend([os.path.join(root, d) for d in dirs])
            
            for search_dir in search_dirs:
                if not os.path.exists(search_dir):
                    continue
                    
                for filename in os.listdir(search_dir):
                    if prefix and not filename.startswith(prefix):
                        continue
                        
                    file_path = os.path.join(search_dir, filename)
                    if os.path.isfile(file_path) and self._is_backup_file(filename):
                        file_stats = os.stat(file_path)
                        
                        backups.append({
                            'filename': filename,
                            'full_path': confined_path(self.backup_directory, file_path),
                            'size_bytes': file_stats.st_size,
                            'size_gb': file_stats.st_size / (1024**3),
                            'created_date': datetime.datetime.fromtimestamp(file_stats.st_ctime, datetime.timezone.utc).replace(tzinfo=None),
                            'modified_date': datetime.datetime.fromtimestamp(file_stats.st_mtime, datetime.timezone.utc).replace(tzinfo=None),
                        })
            
            # Sort by creation date (newest first)
            backups.sort(key=lambda x: x['created_date'], reverse=True)
            
            return backups
        except Exception as e:
            _logger.error("Failed to list backups: %s", str(e))
            raise UserError("Unable to list backups: %s" % e) from e
    
    def delete_backup(self, remote_filename, backup_info=None):
        """Delete backup file from local directory."""
        require_backup_admin(self)
        validate_filename(remote_filename)
        self.ensure_one()
        
        try:
            backup_file_path = (confined_path(self.backup_directory, backup_info['full_path'])
                                if backup_info and backup_info.get('full_path')
                                else self._find_backup_file(remote_filename))
            if os.path.basename(backup_file_path or '') != remote_filename:
                raise UserError('Backup location does not match its filename.')

            if not backup_file_path or not os.path.exists(backup_file_path):
                return {
                    'success': False,
                    'message': "Backup file not found: %s" % remote_filename
                }
            
            os.remove(backup_file_path)
            
            return {
                'success': True,
                'message': "Backup file deleted successfully: %s" % backup_file_path
            }
        except Exception as e:
            return {
                'success': False,
                'message': "Delete failed: %s" % str(e)
            }
    
    def get_storage_info(self):
        """Get local storage information."""
        require_backup_admin(self)
        self.ensure_one()
        
        try:
            # Get directory size
            total_size = self._get_directory_size(self.backup_directory)
            
            # Get disk space
            free_space = self._get_free_disk_space()
            disk_usage = shutil.disk_usage(self.backup_directory)
            
            return {
                'provider_type': 'local',
                'backup_count': len(self.list_backups()),
                'total_backup_size_gb': total_size / (1024**3),
                'free_space_gb': free_space,
                'total_space_gb': disk_usage.total / (1024**3),
                'used_space_gb': (disk_usage.total - disk_usage.free) / (1024**3),
                'storage_path': self.backup_directory,
            }
        except Exception as e:
            _logger.error("Failed to get storage info: %s", str(e))
            return {}
    
    # Private utility methods
    
    def _get_target_directory(self):
        """Get the target directory for new backups."""
        if not self.create_subdirectories or self.directory_pattern == 'none':
            return self.backup_directory
        
        now = datetime.datetime.now()
        
        if self.directory_pattern == 'yyyy-mm-dd':
            subdir = now.strftime('%Y-%m-%d')
        elif self.directory_pattern == 'yyyy/mm':
            subdir = now.strftime('%Y/%m')
        elif self.directory_pattern == 'yyyy/mm/dd':
            subdir = now.strftime('%Y/%m/%d')
        else:
            subdir = ''
        
        return os.path.join(self.backup_directory, subdir)
    
    def _find_backup_file(self, filename):
        validate_filename(filename)
        matches = []
        for root, _dirs, files in os.walk(self.backup_directory):
            if filename in files:
                matches.append(confined_path(self.backup_directory, os.path.join(root, filename)))
        if len(matches) > 1:
            raise UserError("Several backups have this name; an exact recorded location is required.")
        return matches[0] if matches else None
    
    def _is_backup_file(self, filename):
        """Check if filename is a backup file."""
        backup_extensions = ['.zip', '.dump', '.sql', '.tar.gz', '.tgz']
        return any(filename.lower().endswith(ext) for ext in backup_extensions)
    
    def _get_free_disk_space(self):
        """Get free disk space in GB."""
        disk_usage = shutil.disk_usage(self.backup_directory)
        return disk_usage.free / (1024**3)
    
    def _get_directory_size(self, directory):
        """Get total size of directory in bytes."""
        total_size = 0

        for dirpath, dirnames, filenames in os.walk(directory):
            for filename in filenames:
                filepath = os.path.join(dirpath, filename)

                if os.path.isfile(filepath):
                    total_size += os.path.getsize(filepath)

        return total_size
    
    def _verify_backup_integrity(self, file1, file2):
        """Verify that two files are identical.

        Compares them in 1 MiB blocks: no hash to compute, and it stops at the
        first difference. Hashing both files read each one in 4 KiB blocks and
        cost two SHA-256 passes over the whole backup.
        """
        block = 1024 * 1024
        try:
            if os.path.getsize(file1) != os.path.getsize(file2):
                return False
            with open(file1, 'rb') as first, open(file2, 'rb') as second:
                while True:
                    chunk = first.read(block)
                    if chunk != second.read(block):
                        return False
                    if not chunk:
                        return True
        except Exception as e:
            _logger.warning("Backup integrity verification failed: %s", str(e))
            return False

    def discard_partial_upload(self, remote_filename):
        """Remove the staging copies an upload of ``remote_filename`` left behind."""
        require_backup_admin(self)
        validate_filename(remote_filename)
        self.ensure_one()
        stem = f'.{remote_filename}.'
        return self._remove_partial_files(lambda name: name.startswith(stem) and name.endswith('.part'))

    def sweep_stale_partial_uploads(self, max_age_seconds=24 * 3600):
        """Remove staging copies untouched for a day, those of older versions included.

        Older versions staged copies as ``.upload-XXXXXXXX`` without the backup's
        name. A copy in progress is written to all the time, so one whose
        modification time is a day old belongs to a process that stopped.
        """
        require_backup_admin(self)
        self.ensure_one()
        limit = time.time() - max_age_seconds

        def stale(name, path):
            if not (name.startswith('.upload-') or (name.startswith('.') and name.endswith('.part'))):
                return False
            try:
                return os.lstat(path).st_mtime < limit
            except OSError:
                return False
        return self._remove_partial_files(stale, with_path=True)

    def _remove_partial_files(self, matches, with_path=False):
        if not self.backup_directory or not os.path.isdir(self.backup_directory):
            return 0
        removed = 0
        for root, _dirs, files in os.walk(self.backup_directory):
            for name in files:
                path = os.path.join(root, name)
                if not (matches(name, path) if with_path else matches(name)):
                    continue
                try:
                    if os.path.islink(path):
                        continue
                    os.remove(confined_path(self.backup_directory, path))
                    removed += 1
                    _logger.info("Removed an unfinished backup copy: %s", path)
                except (OSError, ValidationError) as error:
                    _logger.warning("Could not remove the unfinished backup copy %s: %s", path, error)
        return removed

    # Validation methods
    @api.constrains('backup_directory')
    def _check_backup_directory(self):
        """Validate backup directory path."""
        for record in self:
            if not record.backup_directory:
                raise ValidationError("Backup directory is required")
            
            if not os.path.isabs(record.backup_directory):
                raise ValidationError("Backup directory must be an absolute path")
    
    @api.constrains('min_free_space_gb', 'max_directory_size_gb')
    def _check_min_free_space(self):
        """Validate minimum free space value."""
        for record in self:
            if record.min_free_space_gb < 0 or record.max_directory_size_gb < 0:
                raise ValidationError("Minimum free space must be non-negative")
