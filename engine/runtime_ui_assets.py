"""Bounded manifest-selected UI files beneath one trusted installed root."""
import os
from pathlib import Path
import re

from engine.runtime_config import parse_json

PREFIX = 'ui/.output/public/'
MANIFEST = 'chombo-ui-manifest.json'
MAX_MANIFEST = 1048576
MAX_ASSET = 16777216
MAX_FILES = 4096


def asset_name(name):
    return (type(name) is str and len(name) <= 512
            and (name == 'index.html' or name.startswith('_nuxt/'))
            and len(name.split('/')) <= 8
            and all(re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', part)
                    for part in name.split('/')))


class RuntimeUIAssets:
    def __init__(self, root):
        self.root = Path(root)
        self.names = {MANIFEST}
        self.files = None
        self.closed = False
        if os.name == 'posix':
            from engine.knowledge_files import KnowledgeFiles
            self.files = KnowledgeFiles(root, self._allowed)

    def _allowed(self, path):
        if path not in {PREFIX + name for name in self.names}:
            raise ValueError('UI_BUILD_UNAVAILABLE')

    def _read(self, name, maximum):
        if self.closed or name not in self.names:
            raise ValueError('UI_BUILD_UNAVAILABLE')
        path = PREFIX + name
        if self.files is not None:
            return self.files.read(path, maximum)
        # Non-POSIX legacy access remains outside POSIX certification.
        target = self.root / path
        if (not target.resolve().is_relative_to(self.root.resolve())
                or any(p.is_symlink() for p in [target, *target.parents]
                       if p == self.root or self.root in p.parents)
                or target.stat().st_size > maximum):
            raise ValueError('UI_BUILD_UNAVAILABLE')
        with target.open('rb') as stream:
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError('UI_BUILD_UNAVAILABLE')
        return raw

    def manifest(self):
        # A later failed manifest read must not retain an earlier file grant.
        self.names = {MANIFEST}
        spec = parse_json(self._read(MANIFEST, MAX_MANIFEST))
        if (type(spec) is not dict or set(spec) != {'version', 'files'}
                or type(spec['version']) is not int or spec['version'] != 1
                or type(spec['files']) is not dict or not 1 <= len(spec['files']) <= MAX_FILES
                or 'index.html' not in spec['files']
                or any(not asset_name(name) or type(digest) is not str
                       or not re.fullmatch(r'[0-9a-f]{64}', digest)
                       for name, digest in spec['files'].items())):
            raise ValueError('UI_BUILD_UNAVAILABLE')
        self.names.update(spec['files'])
        return spec

    def read(self, name):
        if not asset_name(name):
            raise ValueError('UI_BUILD_UNAVAILABLE')
        return self._read(name, MAX_ASSET)

    def close(self):
        self.closed = True
        if self.files is not None:
            self.files.close()
