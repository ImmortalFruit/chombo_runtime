"""Trusted record CLI IO; selection authority must be supplied by its host.

These paths are not exposed as model grants. POSIX descriptors reject links;
atomic publication never replaces an existing destination.
"""
import os
from pathlib import Path
import secrets

from engine.runtime_config import startup_path
from engine.security_ports import FileScope

MAX_BYTES = 64 * 1024 * 1024


def _selected(selected):
    path = Path(selected)
    if '..' in path.parts:
        raise ValueError()
    return startup_path(path)


def read_record_file(selected):
    scope = None
    try:
        path = _selected(selected)
        scope = FileScope(path.parent, allowed_names=(path.name,))
        return scope.read(path.name, MAX_BYTES)
    except (OSError, ValueError, TypeError):
        raise ValueError('RECORD_FILE_UNAVAILABLE') from None
    finally:
        if scope is not None:
            scope.close()


def create_record_file(selected, raw):
    scope = None
    temporary = None
    created = False
    try:
        path = _selected(selected)
        # Validate before creating directories or temporary files.
        if (type(raw) is not bytes or len(raw) > MAX_BYTES
                or not path.name or len(path.name) > 128
                or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-'
                       for c in path.name)):
            raise ValueError()
        scope = FileScope.private_root(path.parent, allowed_names=(path.name,))
        scope._name(path.name)
        if scope.exists(path.name):
            raise ValueError()
        temporary = 'pending-' + secrets.token_hex(16)
        scope.allowed_names = frozenset((path.name, temporary))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=scope.fd)
        created = True
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        scope._alive()
        # link() is atomic and fails if any destination appeared in the race.
        os.link(temporary, path.name, src_dir_fd=scope.fd, dst_dir_fd=scope.fd,
                follow_symlinks=False)
        os.unlink(temporary, dir_fd=scope.fd)
        temporary = None
        os.fsync(scope.fd)
        scope._alive()
    except (OSError, ValueError, TypeError):
        raise ValueError('RECORD_DESTINATION_REJECTED') from None
    finally:
        if scope is not None:
            try:
                if temporary is not None and created:
                    os.unlink(temporary, dir_fd=scope.fd)
            except OSError:
                pass
            finally:
                scope.close()
