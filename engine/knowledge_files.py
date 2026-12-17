"""Read-only POSIX file boundary for trusted knowledge-store composition.

Logical path policy belongs to KnowledgeStore. This port never grants a model
an arbitrary path, directory search, write, or file creation operation.
"""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from weakref import WeakValueDictionary

from engine.runtime_config import startup_path
from engine.security_ports import FileScope, SecurityFailure

_STARTUP_ROOTS = WeakValueDictionary()

def _root(root):
    root=startup_path(root)
    if root in (Path(root.anchor),Path.home()):raise SecurityFailure('SOURCE_ROOT_REJECTED')
    return root


def register_startup_root(root):
    """Trusted bootstrap only, before irreversible host confinement.

    The Runtime retains and closes this read scope. Never exposed in a request,
    serialized grant, or auto-created in response to a failed confined read.
    """
    root=_root(root)
    scope=FileScope(root,allowed_names=('release-manifest.json',))
    _STARTUP_ROOTS[str(root)]=scope
    return scope


class KnowledgeFiles:
    def __init__(self, root, allowed_path, *, root_names=('release-manifest.json',)):
        root = _root(root)
        registered=_STARTUP_ROOTS.get(str(root))
        # Only the standard asset layout borrows a bootstrap scope. Standalone
        # concept-directory grants remain independent, never widen this root.
        self.borrowed=registered is not None and root_names==('release-manifest.json',)
        self.scope=registered if self.borrowed else FileScope(root,allowed_names=root_names)
        self.scope._alive()
        self.closed=False
        self.allowed_path = allowed_path

    @contextmanager
    def _parent(self, path):
        if self.closed:raise SecurityFailure()
        if (type(path) is not str or not path or len(path) > 512
                or PurePosixPath(path).is_absolute() or '\\' in path or ':' in path
                or any(part in ('', '.', '..') for part in path.split('/'))):
            raise SecurityFailure()
        self.allowed_path(path)
        parts = path.split('/')
        current = self.scope
        opened = []
        try:
            for component in parts[:-1]:
                current = current.child(component, allowed_names=(parts[-1],))
                opened.append(current)
            yield current, parts[-1]
        finally:
            for scope in reversed(opened):scope.close()

    def exists(self, path):
        try:
            with self._parent(path) as (scope, name):
                return scope.exists(name)
        except FileNotFoundError:return False

    def read(self, path, maximum):
        with self._parent(path) as (scope, name):
            raw = scope.read(name, maximum)
            scope._alive()
            return raw

    def concepts(self, maximum=1024, *, at_root=False):
        if self.closed:raise SecurityFailure()
        try:
            scope = self.scope if at_root else self.scope.child('concepts', allowed_names=())
            try:
                names = scope.names(maximum=maximum)
                return tuple('concepts/'+name for name in names if name.endswith('.json'))
            finally:
                if scope is not self.scope:scope.close()
        except FileNotFoundError:return ()

    def close(self):
        self.closed=True
        if not self.borrowed:self.scope.close()
