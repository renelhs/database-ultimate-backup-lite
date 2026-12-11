"""Shared boundaries for backup permissions, paths and provider timestamps."""

import datetime
import os
import re
import socket
import uuid

try:
    import resource
except ImportError:  # Windows
    resource = None

from odoo.exceptions import AccessError, ValidationError
from odoo.tools import config, human_size


ADMIN_GROUP = 'database_ultimate_backup_lite.group_backup_admin'

# Identifies this run of the Odoo process in temp-dir owner markers. A server
# reload re-executes Odoo with the same PID (PID 1 in a container), so only a
# value drawn when the module is imported tells a previous run from this one.
_process_token = uuid.uuid4().hex


def _renew_process_token():
    global _process_token  # noqa: PLW0603
    _process_token = uuid.uuid4().hex


# Prefork workers are forked after the master imported the addons, so each
# worker draws its own token instead of sharing the master's.
if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_renew_process_token)


def process_token():
    return _process_token


def process_origin():
    """Name the host and PID namespace in which this process's PIDs are meaningful.

    Containers sharing a temp directory each have their own PID 1, so a PID
    read from a marker is only compared when the marker has the same origin.
    """
    origin = socket.gethostname()
    try:
        origin += ' ' + os.readlink('/proc/self/ns/pid')
    except OSError:
        pass  # no PID namespaces outside Linux
    return origin


def require_backup_admin(records):
    if not records.env.su and not records.env.user.has_group(ADMIN_GROUP):
        raise AccessError('Backup administrator rights are required for this operation.')
    records.check_access('write')


def validate_filename(filename):
    if (not isinstance(filename, str) or not filename or filename in ('.', '..')
            or any(char in filename for char in ('/', '\\', '\x00'))):
        raise ValidationError('A backup filename must be a name, without directory components.')
    return filename


def confined_path(root, candidate, *, allow_root=False):
    root = os.path.realpath(root)
    candidate = os.path.realpath(candidate)
    if os.path.commonpath((root, candidate)) != root or (candidate == root and not allow_root):
        raise ValidationError('The backup path must remain inside its storage directory.')
    return candidate


def utc_datetime(value):
    """Normalize SDK datetimes and Drive RFC3339 strings to Odoo's naive UTC."""
    if not value:
        return None
    if isinstance(value, str):
        value = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime.datetime):
        raise ValidationError('The storage provider returned an invalid backup timestamp.')
    if value.tzinfo is not None:
        value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return value


def cron_time_limit():
    """Return Odoo's real-time limit for a scheduled action in seconds (0: none) and its setting.

    Odoo 18 (like 19) in prefork mode (workers > 0) applies limit_time_real_cron when it
    is 0 or more (0 disables the limit) and limit_time_real when it is -1 (the
    default). In threaded mode it applies limit_time_real_cron only when it is
    above 0, so 0 does not disable the limit there.
    """
    cron_limit = config['limit_time_real_cron']
    if cron_limit > 0 or (cron_limit == 0 and config['workers']):
        return cron_limit, f"limit_time_real_cron = {cron_limit}"
    return (config['limit_time_real'] or 0,
            f"limit_time_real, applied because limit_time_real_cron is {cron_limit}")


class suspended_cpu_limit:
    """Lift the CPU-time limit of this Odoo worker while a backup runs.

    In prefork mode Odoo allows each unit of work ``limit_time_cpu`` seconds
    of CPU (60 by default): before every request and every round of scheduled
    actions, the worker sets RLIMIT_CPU to the CPU time it has used plus that
    allowance, and exits when the kernel sends SIGXCPU. A backup is one unit
    of work that compresses, hashes, checks, encrypts and uploads the whole
    archive, so a large one needs far more than a web request does. The limit
    is raised to the hard limit for the duration and set again the way Odoo
    does on leaving. Odoo's real-time limit for scheduled actions still
    applies, and stops a backup that hangs.

    Does nothing where no such limit is in force: threaded mode, Windows.
    ``limit`` is the allowance that was lifted (None if none was) and
    ``used`` the CPU seconds spent inside the block.
    """

    def __init__(self):
        self.limit = None
        self.used = 0.0
        self._started = None

    @staticmethod
    def _cpu_seconds():
        usage = resource.getrusage(resource.RUSAGE_SELF)
        return usage.ru_utime + usage.ru_stime

    def __enter__(self):
        if resource is None:
            return self
        self._started = self._cpu_seconds()
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
            if soft not in (resource.RLIM_INFINITY, hard):
                resource.setrlimit(resource.RLIMIT_CPU, (hard, hard))
                self.limit = config['limit_time_cpu']
        except (ValueError, OSError):
            pass  # the limit stays as Odoo set it
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self._started is None:
            return
        cpu = self._cpu_seconds()
        self.used = cpu - self._started
        if self.limit is None:
            return
        # Not the value saved on entering: the backup has used more CPU than
        # that, and the kernel would send SIGXCPU at once.
        try:
            _soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
            soft = int(cpu + self.limit)
            if hard != resource.RLIM_INFINITY:
                soft = min(soft, hard)
            resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))
        except (ValueError, OSError):
            pass


MEMORY_FILESYSTEMS = frozenset({'tmpfs', 'ramfs'})


def _unescape_mount_field(field):
    """Decode the octal escapes (``\\040`` for a space) of a /proc/mounts field."""
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), field)


def filesystem_type(path):
    """Return the type of the filesystem holding *path* (``ext4``, ``tmpfs``…), or None.

    Read from /proc/mounts, so only known on Linux: the mount point is the
    longest one that contains the resolved path.
    """
    try:
        with open('/proc/mounts', encoding='utf-8', errors='replace') as mounts:
            lines = mounts.read().splitlines()
    except OSError:
        return None
    target = os.path.realpath(path)
    best, best_type = None, None
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount_point = _unescape_mount_field(parts[1])
        try:
            inside = os.path.commonpath((mount_point, target)) == mount_point
        except ValueError:
            continue
        if inside and (best is None or len(mount_point) >= len(best)):
            best, best_type = mount_point, parts[2]
    return best_type


def is_memory_filesystem(path):
    """Whether *path* is stored in RAM (tmpfs or ramfs), as /tmp is by default since Ubuntu 24.10."""
    return filesystem_type(path) in MEMORY_FILESYSTEMS


def directory_size(path):
    """Total size in bytes of the regular files under *path*, without following links."""
    total = 0
    pending = [path]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue  # removed meanwhile or unreadable
        except OSError:
            continue
    return total


# Odoo stores an attachment's content at ``<first two hex digits>/<sha1>``
# (ir.attachment._file_fname / _get_path in Odoo 18-20). Only names of that
# shape can be attachment files; checklist/, upload/ and anything a third-party
# module writes are never counted as unreferenced.
_ATTACHMENT_FNAME_RE = re.compile(r'([0-9a-f]{2})/\1[0-9a-f]{38}')


def _size(num_bytes):
    return human_size(num_bytes) or '0 bytes'  # human_size(0) is False


class FilestoreUsage:
    """Count the filestore files written to a backup and those no attachment uses.

    Informational only: it never changes what goes into the archive.
    ``referenced`` holds the ``store_fname`` values of ``ir_attachment``.
    Files named in Odoo's ``checklist/`` spool are marked for Odoo's own
    filestore cleanup (the daily autovacuum); the rest are never removed by Odoo.
    """

    def __init__(self, referenced):
        self.referenced = {self.normalize(name) for name in referenced if name}
        self.files = 0
        self.size = 0
        self.unreferenced = {}
        self.marked = set()

    @staticmethod
    def normalize(name):
        # Same cleanup as ir.attachment._full_path.
        return re.sub(r'[.:]', '', name).strip('/\\')

    def add(self, relpath, size):
        name = relpath.replace(os.sep, '/')
        self.files += 1
        self.size += size or 0
        if name.startswith('checklist/'):
            self.marked.add(name[len('checklist/'):])
        elif _ATTACHMENT_FNAME_RE.fullmatch(name) and name not in self.referenced:
            self.unreferenced[name] = size or 0

    def summary(self):
        text = (f"Filestore: {self.files:,} files ({_size(self.size)}) "
                f"added to the backup.")
        if not self.unreferenced:
            return text + " Every attachment file in it is in use."
        count = len(self.unreferenced)
        size = sum(self.unreferenced.values())
        marked = [name for name in self.unreferenced if name in self.marked]
        if count == 1:
            unused = f"1 of them ({_size(size)}) is not used by any attachment."
            cleanup = ("It is marked for Odoo's own cleanup." if marked
                       else "Odoo does not remove it on its own.")
            kept = "It is still in this backup"
        else:
            unused = f"{count:,} of them ({_size(size)}) are not used by any attachment."
            if not marked:
                cleanup = "Odoo does not remove them on its own."
            elif len(marked) == count:
                cleanup = "All of them are marked for Odoo's own cleanup."
            else:
                marked_size = sum(self.unreferenced[name] for name in marked)
                verb = "is" if len(marked) == 1 else "are"
                cleanup = (f"{len(marked):,} of them ({_size(marked_size)}) {verb} marked "
                           f"for Odoo's own cleanup; Odoo does not remove the rest.")
            kept = "They are still in this backup"
        return (f"{text} {unused} {cleanup} {kept}; see "
                f"\"Unreferenced Filestore Files\" in the README.")
