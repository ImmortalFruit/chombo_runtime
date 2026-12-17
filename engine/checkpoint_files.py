"""Closed checkpoint/journal filesystem layout over pinned directory handles."""
from contextlib import contextmanager
from pathlib import Path
import re
from engine.security_ports import FileScope, SecurityFailure

UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}'
PHASES = {'000-prepared.json','001-committed.json','002-delivered.json','001-aborted.json','001-quarantined.json'}
FOLDERS = {'checkpoints','tombstones','restore-requests','recovery-requests','recovery-diagnostics','records','operations'}


class CheckpointFiles:
    def __init__(self, root, *, maximum=64 * 1024 * 1024):
        self.root = Path(root).absolute()  # Logical root; OS aliases normalize only at trusted registration.
        self.maximum = maximum
        self.anchor = FileScope(self.root.resolve(), allowed_names={'index.json'})
        self.directories = {}
        try:
            for name in sorted(FOLDERS):
                self.directories[name] = self.anchor.child(name, create=True)
        except BaseException:
            self.close()
            raise

    def parts(self, path, *, directory=False, write=False):
        path = Path(path).absolute()
        try:
            parts = path.relative_to(self.root).parts
        except ValueError:
            raise SecurityFailure() from None
        if any(p in ('', '.', '..') for p in parts):
            raise SecurityFailure()
        if directory:
            valid = (not parts or len(parts)==1 and parts[0] in FOLDERS or
                     len(parts)==2 and parts[0]=='operations' and re.fullmatch(UUID, parts[1]))
        elif parts == ('index.json',):
            valid = True
        elif len(parts)==2 and parts[0] in FOLDERS-{'operations'}:
            pattern = (r'[0-9a-f]{64}\.json' if parts[0] in {'restore-requests','recovery-requests'} else
                       r'(?:hand|match)--?[0-9]+-[0-9a-f]{8}\.json' if parts[0]=='records' else UUID+r'\.json')
            valid = re.fullmatch(pattern, parts[1])
        elif len(parts)==3 and parts[0]=='operations' and re.fullmatch(UUID, parts[1]):
            valid = parts[2] in PHASES if write else re.fullmatch(r'[0-9]{3}-[a-z-]{1,32}\.json',parts[2])
        else:
            valid = False
        if not valid:
            raise SecurityFailure()
        return parts

    @staticmethod
    def ensure(scope):
        try:
            scope._alive()
        except OSError:
            raise SecurityFailure() from None

    @contextmanager
    def directory(self, parts):
        self.ensure(self.anchor)
        if not parts:
            yield self.anchor
        elif len(parts)==1:
            scope = self.directories[parts[0]]
            self.ensure(scope)
            yield scope
        else:
            scope = self.directories['operations'].child(parts[1])
            try:
                yield scope
            finally:
                scope.close()

    def mkdir(self, path):
        parts = self.parts(path, directory=True)
        if len(parts)<2:
            with self.directory(parts):pass
        else:
            scope = self.directories['operations'].child(parts[1], create=True, exclusive=True)
            scope.close()

    def exists(self, path):
        parts = self.parts(path)
        try:
            with self.directory(parts[:-1]) as scope:
                return scope.exists(parts[-1])
        except FileNotFoundError:
            return False

    def read(self, path):
        parts = self.parts(path)
        with self.directory(parts[:-1]) as scope:
            return scope.read(parts[-1], self.maximum)

    def write(self, path, payload):
        parts = self.parts(path, write=True)
        if len(payload)>self.maximum:
            raise SecurityFailure('RESOURCE_LIMIT')
        with self.directory(parts[:-1]) as scope:
            scope.replace(parts[-1],payload)

    def size(self, path):
        parts = self.parts(path)
        with self.directory(parts[:-1]) as scope:
            return scope.size(parts[-1])

    def unlink(self, path):
        parts = self.parts(path, write=True)
        with self.directory(parts[:-1]) as scope:
            scope.unlink(parts[-1])

    def operation_directories(self):
        scope = self.directories['operations']
        return [self.root/'operations'/name for name in scope.names() if re.fullmatch(UUID,name)]

    def paths(self, folder, pattern='*.json'):
        folder = Path(folder)
        parts = self.parts(folder, directory=True)
        if pattern in ('*/*.json','*/000-prepared.json') and parts==('operations',):
            result=[]
            for directory in self.operation_directories():
                paths=self.paths(directory)
                result.extend(paths if pattern=='*/*.json' else [p for p in paths if p.name=='000-prepared.json'])
                if len(result)>8192:raise SecurityFailure('RESOURCE_LIMIT')
            return result
        if pattern!='*.json':raise SecurityFailure()
        result=[]
        try:
            with self.directory(parts) as scope:
                for name in scope.names():
                    path=folder/name
                    try:self.parts(path)
                    except SecurityFailure:continue
                    # Inspect only registered names, and never follow a link.
                    scope.size(name)
                    result.append(path)
        except FileNotFoundError:
            return []
        return result

    def all_json(self):
        result=[self.root/'index.json'] if self.exists(self.root/'index.json') else []
        for name in sorted(FOLDERS-{'operations'}):result.extend(self.paths(self.root/name))
        result.extend(self.paths(self.root/'operations','*/*.json'))
        return result

    def close(self):
        for scope in self.directories.values():scope.close()
        self.directories.clear()
        self.anchor.close()
