"""Final-port checks for Chombo use; never grants repository maintenance powers.

These bounded in-process checks do not sandbox an independent host shell.
Unsupported host paths remain disabled. Payload seals prove preparation by the
same adapter, not consent, ownership, qualification, or host acceptance.
"""
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import stat
import secrets
from threading import RLock
import time
import weakref

from engine.byok_contract import canonical

_STARTUP_FILE_SCOPES = weakref.WeakValueDictionary()


def register_file_scope(root):
    """Trusted bootstrap only: retain an owner before irreversible confinement.

    Never called from a request or after a failed read. Registration supplies no
    new OS permission and does not turn a path string into a model grant.
    """
    scope = FileScope(root)
    _STARTUP_FILE_SCOPES[str(scope.root)] = scope
    return scope


class SecurityFailure(ValueError):
    def __init__(self, code='SECURITY_BOUNDARY_REJECTED'):
        self.code = code
        super().__init__(code)


class PayloadSeals:
    """Freeze exact prepared bytes at the last transport port, with finite life."""
    def __init__(self, *, clock=time.monotonic, capacity=256, ttl=900):
        self.clock, self.capacity, self.ttl = clock, capacity, ttl
        self.entries = OrderedDict()
        self.attempts = weakref.WeakSet()
        self.closed = False
        self.lock = RLock()

    @staticmethod
    def digest(value):
        try:
            raw = canonical(value)
            if len(raw) > 1048576:
                raise SecurityFailure()
            return hashlib.sha256(raw).hexdigest()
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise SecurityFailure() from None

    def _prune(self):
        if self.closed:
            raise SecurityFailure()
        for key, deadline in list(self.entries.items()):
            if self.clock() >= deadline:
                del self.entries[key]

    def register(self, value):
        key = self.digest(value)
        with self.lock:
            self._prune()
            if key not in self.entries and len(self.entries) >= self.capacity:
                raise SecurityFailure('RESOURCE_LIMIT')
            self.entries[key] = self.clock() + self.ttl
        return value

    def consume(self, value, attempt):
        key = self.digest(value)
        with self.lock:
            self._prune()
            if key not in self.entries or attempt in self.attempts:
                raise SecurityFailure()
            self.attempts.add(attempt)

    def close(self):
        with self.lock:
            self.entries.clear()
            self.attempts.clear()
            self.closed = True


def storage_roots(assets, data, logs):
    """Startup-only roots: no broad root or bidirectional overlap with assets."""
    assets, data, logs = (Path(p).resolve() for p in (assets, data, logs))
    for root in (data, logs):
        if (root == Path(root.anchor) or root == Path.home().resolve()
                or root == assets or assets in root.parents or root in assets.parents):
            raise SecurityFailure('STORAGE_ROOT_REJECTED')
    return assets, data, logs


class FileScope:
    """POSIX descriptor-anchored regular files; no path traversal or link reads.

    The caller registers this root at trusted startup. This is not a general
    filesystem handle for model adapters. Non-POSIX hosts are unsupported here.
    No directory enumeration, overwrite, shell, or environment API is exposed.
    """
    def __init__(self, root, *, allowed_names=None):
        self.allowed_names = None if allowed_names is None else frozenset(allowed_names)
        self.parent = None
        self.component = None
        self.registered_owner = None
        self.root = Path(root).absolute()
        if '..' in self.root.parts:
            raise SecurityFailure()
        self.lock = RLock()
        self.fd = None
        if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW'):
            raise SecurityFailure('HOST_UNSUPPORTED')
        owners = [scope for path,scope in list(_STARTUP_FILE_SCOPES.items())
                  if self.root.is_relative_to(Path(path))]
        owner = max(owners,key=lambda scope:len(scope.root.parts)) if owners else None
        if owner is not None:
            owner._alive()
            current = os.dup(owner.fd)
            components = self.root.relative_to(owner.root).parts
            self.registered_owner = owner
        else:
            current = os.open(self.root.anchor, os.O_RDONLY | os.O_DIRECTORY)
            components = self.root.parts[1:]
        try:
            for component in components:
                following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = following
            self.fd = current
        except OSError:
            os.close(current)
            raise SecurityFailure() from None

    @classmethod
    def private_root(cls,root,*,allowed_names=None):
        """Trusted startup only: create missing components without following links."""
        root=Path(root).absolute()
        if os.name!='posix' or not hasattr(os,'O_NOFOLLOW'):raise SecurityFailure('HOST_UNSUPPORTED')
        owners=[scope for path,scope in list(_STARTUP_FILE_SCOPES.items()) if root.is_relative_to(Path(path))]
        owner=max(owners,key=lambda scope:len(scope.root.parts)) if owners else None
        if owner is not None:
            owner._alive();current=os.dup(owner.fd);components=root.relative_to(owner.root).parts
        else:
            current=os.open(root.anchor,os.O_RDONLY|os.O_DIRECTORY);components=root.parts[1:]
        try:
            for component in components:
                if component in ('.','..'):raise SecurityFailure()
                try:
                    following=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=current)
                except FileNotFoundError:
                    try:os.mkdir(component,0o700,dir_fd=current)
                    except FileExistsError:pass
                    following=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=current)
                os.close(current);current=following
            result=object.__new__(cls)
            result.root=root;result.parent=None;result.component=None
            result.registered_owner=owner
            result.allowed_names=None if allowed_names is None else frozenset(allowed_names)
            result.fd=current;result.lock=RLock();current=None
            return result
        except OSError:raise SecurityFailure() from None
        finally:
            if current is not None:os.close(current)

    def _name(self, name):
        if (type(name) is not str or not name or len(name) > 128 or name in ('.', '..')
                or (self.allowed_names is not None and name not in self.allowed_names)
                or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in name)):
            raise SecurityFailure()
        return name

    def _alive(self):
        if self.fd is None:
            raise SecurityFailure()
        if getattr(self,'registered_owner',None) is not None:
            self.registered_owner._alive()
        # The retained handle anchors all operations; additionally reject a root
        # renamed/replaced since registration, rather than silently follow it.
        info = os.fstat(self.fd)
        if self.parent is None:
            current = os.stat(self.root, follow_symlinks=False)
        else:
            self.parent._alive()
            current = os.stat(self.component, dir_fd=self.parent.fd, follow_symlinks=False)
        if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise SecurityFailure()

    def child(self, name, *, create=False, exclusive=False, allowed_names=None):
        # Directory names are checked separately from the file-name grant. Only
        # trusted layout composition uses this method; no adapter receives it.
        if (type(name) is not str or not name or len(name) > 128 or name in ('.', '..')
                or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in name)):
            raise SecurityFailure()
        with self.lock:
            try:
                self._alive()
            except OSError:
                raise SecurityFailure() from None
            try:
                if create:
                    try:
                        os.mkdir(name, 0o700, dir_fd=self.fd)
                        os.fsync(self.fd)
                    except FileExistsError:
                        if exclusive:
                            raise
                descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
                child = object.__new__(FileScope)
                child.allowed_names = None if allowed_names is None else frozenset(allowed_names)
                child.root, child.parent, child.component = self.root / name, self, name
                child.fd, child.lock = descriptor, RLock()
                return child
            except FileNotFoundError:
                raise
            except OSError:
                raise SecurityFailure() from None

    def names(self, maximum=8192):
        with self.lock:
            try:
                self._alive()
                result = []
                with os.scandir(self.fd) as entries:
                    for entry in entries:
                        if len(result) >= maximum:
                            raise SecurityFailure('RESOURCE_LIMIT')
                        result.append(entry.name)
                return sorted(result)
            except OSError:
                raise SecurityFailure() from None

    def size(self, name):
        self._name(name)
        with self.lock:
            try:
                self._alive()
                return self._regular(name).st_size
            except OSError:
                raise SecurityFailure() from None

    def _regular(self, name):
        info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SecurityFailure()
        return info

    def exists(self, name):
        self._name(name)
        with self.lock:
            try:
                self._alive()
            except OSError:
                raise SecurityFailure() from None
            try:
                self._regular(name)
                return True
            except FileNotFoundError:
                return False
            except OSError:
                raise SecurityFailure() from None

    def verify_handle(self, name, descriptor):
        self._name(name)
        with self.lock:
            try:
                self._alive()
                current = self._regular(name)
                held = os.fstat(descriptor)
                if ((current.st_dev, current.st_ino) != (held.st_dev, held.st_ino)
                        or not stat.S_ISREG(held.st_mode) or held.st_nlink != 1):
                    raise SecurityFailure()
            except OSError:
                raise SecurityFailure() from None

    def lock_handle(self, name):
        """Open a registered persistent lock without truncating or following it."""
        self._name(name)
        with self.lock:
            descriptor = None
            try:
                self._alive()
                try:
                    before = self._regular(name)
                except FileNotFoundError:
                    before = None
                flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
                if before is None:
                    flags |= os.O_CREAT | os.O_EXCL
                try:
                    descriptor = os.open(name, flags, 0o600, dir_fd=self.fd)
                except FileExistsError:
                    # Another startup may have created it. Stop without opening
                    # the raced path or silently replacing its persistent inode.
                    raise SecurityFailure('LOCK_CREATION_RACED') from None
                self.verify_handle(name, descriptor)
                held = os.fstat(descriptor)
                if before is not None and (before.st_dev, before.st_ino, before.st_ctime_ns) != (held.st_dev, held.st_ino, held.st_ctime_ns):
                    raise SecurityFailure()
                result, descriptor = descriptor, None
                return result
            except OSError:
                raise SecurityFailure() from None
            finally:
                if descriptor is not None:
                    os.close(descriptor)

    def append_handle(self, name):
        self._name(name)
        with self.lock:
            descriptor = None
            try:
                self._alive()
                descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                                     0o600, dir_fd=self.fd)
                self.verify_handle(name, descriptor)
                result, descriptor = descriptor, None
                return result
            except OSError:
                raise SecurityFailure() from None
            finally:
                if descriptor is not None:
                    os.close(descriptor)

    def unlink(self, name):
        self._name(name)
        with self.lock:
            try:
                self._alive()
                self._regular(name)
                os.unlink(name, dir_fd=self.fd)
                os.fsync(self.fd)
            except OSError:
                raise SecurityFailure() from None

    def move(self, source, destination):
        self._name(source)
        self._name(destination)
        with self.lock:
            try:
                self._alive()
                self._regular(source)
                if self.exists(destination):
                    self._regular(destination)
                os.replace(source, destination, src_dir_fd=self.fd, dst_dir_fd=self.fd)
                os.fsync(self.fd)
            except OSError:
                raise SecurityFailure() from None

    def read(self, name, maximum):
        self._name(name)
        if type(maximum) is not int or not 0 <= maximum <= 90 * 1024 * 1024:
            raise SecurityFailure()
        with self.lock:
            try:
                self._alive()
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
                with os.fdopen(fd, 'rb') as stream:
                    before = os.fstat(stream.fileno())
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise SecurityFailure()
                    if before.st_size > maximum:
                        raise SecurityFailure('RESOURCE_LIMIT')
                    raw = stream.read(maximum + 1)
                    after = os.fstat(stream.fileno())
                    if (len(raw) > maximum or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                        raise SecurityFailure()
                    return raw
            except OSError:
                raise SecurityFailure() from None

    def create(self, name, payload):
        self._name(name)
        if type(payload) is not bytes or len(payload) > 90 * 1024 * 1024:
            raise SecurityFailure()
        with self.lock:
            try:
                self._alive()
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(self.fd)
            except OSError:
                raise SecurityFailure() from None

    def replace(self, name, payload):
        """Replace only this registered managed name; never follow its target."""
        self._name(name)
        if type(payload) is not bytes or len(payload) > 90 * 1024 * 1024:
            raise SecurityFailure()
        with self.lock:
            temporary = 'pending-' + secrets.token_hex(16)
            created = False
            try:
                self._alive()
                try:
                    old = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
                except FileNotFoundError:
                    old = None
                if old is not None and (not stat.S_ISREG(old.st_mode) or old.st_nlink != 1):
                    raise SecurityFailure()
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
                created = True
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                self._alive()
                os.replace(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
                created = False
                os.fsync(self.fd)
            except OSError:
                raise SecurityFailure() from None
            finally:
                if created:
                    os.unlink(temporary, dir_fd=self.fd)

    def close(self):
        with self.lock:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None

    def __del__(self):
        if getattr(self, 'fd', None) is not None:
            os.close(self.fd)
            self.fd = None


class SelectedFileGrants:
    """One selected regular file, retained handle, owner/purpose/expiry bound.

    Only a trusted file-picker host may call issue(). The JSON-facing consumer
    receives no path, directory capability, or method for issuing grants.
    """
    def __init__(self, *, clock=time.monotonic, capacity=32):
        self.clock, self.capacity = clock, capacity
        self.entries = {}
        self.lock = RLock()

    def _prune(self):
        for token, entry in list(self.entries.items()):
            if self.clock() >= entry['deadline']:
                os.close(entry['fd'])
                del self.entries[token]

    def issue(self, owner, purpose, selected_path, *, maximum=1048576, ttl=300):
        if (type(owner) is not str or not owner or purpose not in ('RECORD_IMPORT','CONDITION_IMPORT')
                or type(maximum) is not int or not 1 <= maximum <= 90 * 1024 * 1024
                or type(ttl) is not int or not 1 <= ttl <= 300):
            raise SecurityFailure()
        with self.lock:
            self._prune()
            if len(self.entries) >= self.capacity:
                raise SecurityFailure('RESOURCE_LIMIT')
            path = Path(selected_path).absolute()
            scope = FileScope(path.parent)
            descriptor = None
            try:
                # Host selection binds a single file handle. No model-provided
                # basename/path is ever used by read() or revoke().
                descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=scope.fd)
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
                    raise SecurityFailure()
                token = secrets.token_urlsafe(32)
                self.entries[token] = dict(owner=owner,purpose=purpose,fd=descriptor,
                    stamp=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns),
                    maximum=maximum,deadline=self.clock()+ttl)
                descriptor = None
                return token
            except OSError:
                raise SecurityFailure() from None
            finally:
                if descriptor is not None:
                    os.close(descriptor)
                scope.close()

    def read(self, owner, purpose, token):
        with self.lock:
            self._prune()
            entry = self.entries.get(token) if type(token) is str else None
            if entry is None or (owner,purpose) != (entry['owner'],entry['purpose']):
                raise SecurityFailure()
            fd = entry['fd']
            def unchanged():
                info = os.fstat(fd)
                return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                    (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns) == entry['stamp'])
            try:
                if not unchanged():
                    raise SecurityFailure()
                os.lseek(fd,0,os.SEEK_SET)
                chunks=[]; remaining=entry['maximum']+1
                while remaining:
                    part=os.read(fd,min(65536,remaining))
                    if not part:break
                    chunks.append(part);remaining-=len(part)
                raw=b''.join(chunks)
                if len(raw)>entry['maximum'] or not unchanged():
                    raise SecurityFailure()
                return raw
            except OSError:
                raise SecurityFailure() from None

    def revoke(self, owner, token):
        with self.lock:
            entry=self.entries.get(token) if type(token) is str else None
            if entry is None or entry['owner']!=owner:
                raise SecurityFailure()
            os.close(entry['fd']);del self.entries[token]

    def close(self):
        with self.lock:
            for entry in self.entries.values():os.close(entry['fd'])
            self.entries.clear()
